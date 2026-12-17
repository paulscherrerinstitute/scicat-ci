# A cronjob that expires and submits deletion for datasets marked for deletion

[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

## Workflow

In short, each part has a single role:

1. A job (`markedForDeletion` or `revertMarkForDeletion`) is submitted. The
   backend only validates it and publishes it on RabbitMQ.
2. A RabbitMQ listener (Node-RED) changes the datasets' lifecycle, right
   after the job is created: it flags them as `markedForDeletion`, or
   restores them on a revert. It then sets the job's status, telling
   whether that worked (see [Job statuses](#job-statuses)).
3. This cronjob decides when to email: on its schedule it reads the job and
   dataset state, and submits `notification` jobs (and the `delete` job at
   the end of the grace period). It never sends emails itself.
4. Node-RED picks up each `notification` job, looks up the owner group's
   emails and completes the job, which makes scicat-backend send the email.

So nothing is emailed when a job is created, only later on the cronjob's
schedule.

In detail:

1. A SciCat job with `type`: `markedForDeletion`, `datasetList`: the
   datasets, `jobParams.deletionCode`: the reason and
   `jobParams.retentionTime`: the grace period (e.g. `3M`, a number and a
   unit among `Y`, `M`, `d`, restricted to the allowed values by the job
   config) is created. Every dataset must be linked to exactly one proposal,
   else the job config rejects the job. It is created either:
   - from the frontend or the API, when a user marks datasets, or
   - by the `mark-expired` command (see [Commands](#commands)), with
     `deletionCode` `EXPIRED` and `retentionTime` `EXPIRED_RETENTION_TIME`,
     for the datasets whose `datasetlifecycle.archiveRetentionTime` has
     passed and that are linked to exactly one proposal (the others are
     skipped), at most `EXPIRED_MAX_DATASETS` per run, the oldest first.
2. A RabbitMQ listener (Node-RED) picks up the job on creation, flags each
   dataset as `markedForDeletion`, then sets the job `finishedSuccessful`
   (or `finishedUnsuccessful` if some or all could not be flagged).
3. This service runs periodically (e.g. daily) and re-confirms every
   `markedForDeletion` job whose next check-in is due — once every
   retention step (currently 1 month), regardless of the job's own grace
   period: a job with a 1-year grace period is still re-checked monthly
   throughout the year, not just once at the end. Only jobs Node-RED has
   finished are checked in, whether it succeeded or not, since which
   datasets are actually flagged is checked anyway; a job this service never
   checked in is due right away. The grace period is counted from the job's
   creation. The check-ins are recorded in `jobResultObject` (`verifiedAt`,
   and `lastVerifiedAt` in milliseconds since the epoch, so that the job
   list can compare it: the v3 list turns ISO strings into dates). Every check-in notifies the owner groups of the
   datasets the job still handles (see
   [Datasets of a job](#datasets-of-a-job) and
   [Notifications](#notifications)).
4. Once a job's full grace period has elapsed, it checks which of its
   datasets it still handles — a dataset may have been restored in the
   meantime (by a `revertMarkForDeletion` job), and possibly marked again
   by a later job (see [Datasets of a job](#datasets-of-a-job)).
   Whatever it still handles gets submitted as a new `delete` job, with the
   original job's `jobParams.deletionCode` (the reason of the deletion, also
   shown in every notification). The code is required when the job is
   created, so a job without one is reported as an error on every run. The
   original job is then closed, with `jobResultObject.closedAt` and
   `closedReason` `expired`, so it's never picked up again — even if nothing
   ended up marked, meaning no `delete` job was submitted.
5. In the same run, every `revertMarkForDeletion` job not notified yet,
   that Node-RED is done with (`finishedSuccessful` or
   `finishedUnsuccessful`), submits one `notification` job per proposal and
   owner group of its datasets actually restored, i.e. no longer marked (with
   `jobParams.reverted`, and `jobParams.reason`: the revert's reason, its
   lines joined), then records `jobResultObject.lastVerifiedAt`, as
   for a check-in, so it's notified only once. The two steps are
   independent: a failure in one does not prevent the other.

### Datasets of a job

`datasetList` is never modified once a job is created — it's a snapshot of
what was originally marked, kept for auditing. Which of its datasets the job
still handles is decided fresh, at every check-in (for the notification) and
right before submitting the `delete` job, rather than tracked on the job over
time. A dataset is handled only if:

- it is still marked for deletion (`archiveStatusMessage`), and
- no `revertMarkForDeletion` job created after the job lists it, whatever
  its status: a pending or failed revert also keeps the dataset from being
  deleted, as its owners asked to keep it. A revert drops the dataset from
  the job for good: if it is marked again later, the new job handles it,
  with its own grace period, so the earlier job neither notifies about it
  nor deletes it.

Once all its datasets were reverted, the job is closed, with
`jobResultObject.closedAt` and `closedReason` `allReverted` (rather than
`expired`, when both apply), and never picked up again: none of its datasets
can come back, since marking them again creates a new job.

That keeps `revertMarkForDeletion` simple too: restoring a dataset only ever
touches the dataset itself, never any `markedForDeletion` job.

### Job statuses

A job's status is only set by whoever carries it out, and says whether that
worked. This cronjob never sets a status: it records its own follow-up in
`jobResultObject`. Every job starts with the backend's default status,
`jobSubmitted`. Then, by job type:

- `markedForDeletion`, set by Node-RED:
  - `jobSubmitted`: the datasets are not flagged yet. Not checked in.
  - `finishedSuccessful`: all the datasets were flagged.
  - `finishedUnsuccessful`: some or all could not be flagged.

  Both finished statuses are checked in, until this cronjob closes the job
  (`jobResultObject.closedAt`, `closedReason`).
- `revertMarkForDeletion`, set by Node-RED:
  - `jobSubmitted`: the datasets are not restored yet.
  - `finishedSuccessful`: all the datasets were restored.
  - `finishedUnsuccessful`: some or all could not be restored.

  Once finished either way, on its next run this cronjob emails the owner
  groups of the datasets actually restored ("Deletion cancelled"), checked
  on the datasets themselves (no longer marked), and writes the time to
  `jobResultObject.lastVerifiedAt`, so that it never emails them again for
  this job, even if none was restored.

  Whatever its status, a revert keeps its datasets from being deleted (see
  [Datasets of a job](#datasets-of-a-job)). The datasets it could not
  restore stay flagged, but no job deletes them; a new revert can restore
  them.
- `notification`, set by Node-RED:
  - `finishedSuccessful`: the `contactEmails` were looked up, and this
    update makes scicat-backend send the email.
  - `finishedUnsuccessful`: the lookup or the email failed, no email sent.
- `delete`: submitted by this cronjob with `jobSubmitted`, then updated by
  the archive system as it processes the deletion.

With the status of a `markedForDeletion` or `revertMarkForDeletion` job,
Node-RED also records in its `jobResultObject`:

- `datasetsTotal`: how many datasets the job lists.
- `datasetsFailed`: how many of them could not be flagged, or restored.
- `result`: one entry per dataset, in the same layout as retrieve jobs
  (`datasetId`): `{datasetId, status: "updated"}`, or
  `{datasetId, status: "failed", error}`. The failed ones can be submitted
  again in a new job.

The submitter of a `markedForDeletion`, `revertMarkForDeletion` or `delete`
job (its `contactEmail`, by default the submitting user's email) is emailed
when the job is submitted, and once it is finished, successfully or not. The
email's dataset table then has a Result column, from `result`, and a failure
says how many datasets could not be processed. For `markedForDeletion` and
`revertMarkForDeletion` jobs, the finished email is only sent while
`jobResultObject.lastVerifiedAt` is not set, i.e. on Node-RED's update: this
cronjob's later updates keep the finished status and would email again.

## Commands

The same image runs two independent commands, each meant as its own cronjob:

- `python main.py retention` (the default): checks in the due
  `markedForDeletion` jobs (steps 3 and 4) and notifies the
  `revertMarkForDeletion` jobs (step 5).
- `python main.py mark-expired`: submits one `markedForDeletion` job per
  owner group (split above 1000 datasets) for the unpublished, retrievable
  datasets (i.e. archived and not deleted) on PSI storage whose archive
  retention time has passed and that are not marked for deletion yet. It
  only submits the jobs: everything after is the same as for a job from the
  frontend or the API.

  Only the datasets linked to exactly one proposal are marked, i.e. whose
  `proposalIds` has one entry, neither null nor empty. The job config rejects
  a `markedForDeletion` job, from any client, if one of its datasets does not
  meet this. The others are left as they are: the ones without a proposal get
  marked on a later run once linked to one, the ones with several are not
  supported yet.

  A run marks at most `EXPIRED_MAX_DATASETS` datasets, the oldest
  `datasetlifecycle.archiveRetentionTime` first, so a backlog is spread over
  several runs instead of emailing every owner group on the same day. A group
  split across runs gets a job, and its emails, per run. Datasets that can't
  be marked take up the cap again on every run: if the same groups keep
  failing, fix them or raise the cap.

## Notifications

Every notification is a `notification` job, one per proposal and owner group
of the datasets concerned. Node-RED updates the job with the group's
`contactEmails`, and scicat-backend sends the email. They are sent:

- **Datasets scheduled for deletion**, with the expiry date and the deletion
  code: at every check-in of a `markedForDeletion` job before its grace
  period has elapsed, for the datasets it still handles (see
  [Datasets of a job](#datasets-of-a-job)). It tells the group how to keep
  them: contact the PI, if known, or reply to the email.
- **Datasets being deleted** (`jobParams.expired`): at the check-in at
  which its grace period has elapsed, for the datasets it still handles, the
  same ones as the `delete` job.
- **Deletion cancelled** (`jobParams.reverted`): once per
  `revertMarkForDeletion` job, at the first run after Node-RED is done with
  it, for the job's datasets actually restored (no longer marked). Its
  datasets that could not be restored are kept, but not reported here.

Each names the proposal (`jobParams.proposalId`), with its `title` and the
PI's name (`pi_firstname`, `pi_lastname`); the PI is not a recipient. The
title equals the proposal ID for proposals without one, as set by the proposals
sync. The title and PI are left out, with a warning in the logs:

- for a proposal that is not found, or that the `SCICAT_USERNAME` account
  can't read: it must be able to read every proposal (e.g. be in the
  backend's proposals admin groups);
- for all the proposals of a job, if their lookup fails, e.g. because the SDK
  can't parse one of them.

The job config only lets datasets with exactly one proposal be marked. For
the ones marked before it did, or changed since:

- with several proposals, only the first is named;
- without a proposal, or with a null or empty one, they are left out of every
  notification and only logged, but still deleted at expiry unless reverted.

The **scheduled for deletion** emails also link to the frontend's dataset
list filtered by the owner group (if scicat-backend has
`SCICAT_FRONTEND_URL`), and tell the PI to switch to the "Retrievable" view,
select only the datasets listed in the email (its dataset table has a
Proposal column with each dataset's `proposalIds`) and click "Revert
deletion" (the URL can't set the view). The backend only lets a PI revert
datasets that have a proposal and whose proposals are all theirs, and
requires the PI to be a member of the owner group (the job's ownerGroup); for
that or any other problem, the email says to reply to it. Anyone who can't
reach the PI, or gets an email without one, is also told to reply to the
email, which reaches the admins, who can always revert. The frontend drops
the owner group from the link if the user disabled the "Group" filter in
their filter settings; the list then shows all the datasets they can access.
This is in the email template,
`helm/configs/backend-next/notification-template.html`, not in this cronjob.

Also:

- A `markedForDeletion` check-in with no dataset left to handle (all
  reverted, or none flagged) sends no notification, and is recorded as
  usual. With all reverted, the job is also closed (see
  [Datasets of a job](#datasets-of-a-job)).
- If submitting a notification fails, the check-in (`lastVerifiedAt`) is
  not recorded, so the job is retried on the next run.
- Nothing is sent when a `markedForDeletion` job is created, nor for the
  `delete` job: the first email comes with the first check-in.

## Getting started

The easiest way to set up a dev environment is to use the provided compose file.

```bash
docker-compose -f docker-compose.dev.yml up --build
```

## Docker

Variables to be supplied for docker run:

- SCICAT_ENDPOINT
- SCICAT_USERNAME
- SCICAT_PASSWORD
- EXPIRED_RETENTION_TIME (`mark-expired` only): grace period of the datasets
  marked by `mark-expired`, e.g. `3M`, one of the values allowed by the job
  config
- EXPIRED_MAX_DATASETS (`mark-expired` only, optional): maximum number of
  datasets marked per run, a positive integer, 1000 by default (see
  [Commands](#commands))

```bash
IMAGE_NAME=<IMAGE_NAME>
docker build -t $IMAGE_NAME .
docker run -e "SCICAT_ENDPOINT=<SCICAT_ENDPOINT>" \
  -e "SCICAT_USERNAME=<SCICAT_USERNAME>" \
  -e "SCICAT_PASSWORD=<SCICAT_PASSWORD>" \
  -e "EXPIRED_RETENTION_TIME=<EXPIRED_RETENTION_TIME>" \
  $IMAGE_NAME python main.py [retention|mark-expired]
```
