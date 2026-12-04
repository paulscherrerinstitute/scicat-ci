from datetime import datetime, timezone

from scicat import (
    ExpiredDatasetsRepository,
    MarkedForDeletionJobsRepository,
    RevertMarkForDeletionJobsRepository,
    SciCatAuth,
    max_datasets_from_env,
    retention_time_from_env,
    submit_expired_marked_for_deletion,
)
from utils import log


class RetentionOrchestrator:
    """
    Notifies the owner groups of "markedForDeletion" jobs due for a check-in
    and records the check-in, until their grace period expires. Then notifies
    the owner groups of "revertMarkForDeletion" jobs, once per job.

    Which jobs are due is decided by the database query itself.
    """

    def __init__(self):
        self.scicat_instance = SciCatAuth.from_env()
        self.jobs = MarkedForDeletionJobsRepository()
        self.reverts = RevertMarkForDeletionJobsRepository()

    def orchestrate(self):
        """Checks in every due markedForDeletion job, then notifies every new revertMarkForDeletion job."""
        log.info("==== Retention check started ====")
        log.info(f"Connecting to scicat on {self.scicat_instance.url}")
        self.scicat_instance.authenticate()
        now = datetime.now(timezone.utc)
        # Each step is isolated: a failure in one does not prevent the other
        for step in (self._check_in_marked_jobs, self._notify_reverts):
            try:
                step(now)
            except Exception as e:
                log.error(f"Failed {step.__name__}: {e}")
        log.info("==== Retention check finished ====")

    def _check_in_marked_jobs(self, now):
        processed = 0
        for job in self.jobs.due_jobs(now):
            processed += 1
            try:
                job.advance(now)
            except Exception as e:
                log.error(f"Failed to process job {job.id}: {e}")
        log.info(f"{processed} job(s) due for a check-in")

    def _notify_reverts(self, now):
        processed = 0
        for job in self.reverts.unnotified_jobs():
            processed += 1
            try:
                job.notify(now)
            except Exception as e:
                log.error(f"Failed to notify revert job {job.id}: {e}")
        log.info(f"{processed} revert job(s) notified")


class MarkExpiredOrchestrator:
    """
    Marks for deletion, with deletionCode EXPIRED, the datasets whose archive
    retention time has passed: one "markedForDeletion" job per owner group.
    Only the datasets linked to a proposal.

    At most EXPIRED_MAX_DATASETS datasets per run (unset: all), the oldest
    archive retention time first, so that a backlog is marked, and its owner
    groups emailed, over several runs. A group cut by the cap has the rest
    of its datasets marked by later runs, in separate jobs.

    It only submits the jobs. What follows (flagging the datasets, the grace
    period, notifications, deletion) is the same as for any markedForDeletion
    job, whether submitted from here, the API or the frontend.
    """

    def __init__(self):
        self.scicat_instance = SciCatAuth.from_env()
        self.retention_time = retention_time_from_env("EXPIRED_RETENTION_TIME")
        self.max_datasets = max_datasets_from_env("EXPIRED_MAX_DATASETS")
        self.datasets = ExpiredDatasetsRepository()

    def orchestrate(self):
        """Submits markedForDeletion jobs for the expired datasets not marked yet, up to the cap."""
        log.info("==== Mark expired datasets started ====")
        log.info(f"Connecting to scicat on {self.scicat_instance.url}")
        self.scicat_instance.authenticate()
        now = datetime.now(timezone.utc)
        pids_by_group = self.datasets.expired_pids_by_owner_group(
            now, self.max_datasets
        )
        submitted, failed = 0, 0
        for owner_group, pids in pids_by_group.items():
            try:
                submit_expired_marked_for_deletion(
                    owner_group, pids, self.retention_time
                )
                submitted += len(pids)
            except Exception as e:
                failed += 1
                log.error(f"Failed to mark expired datasets of {owner_group}: {e}")
        log.info(
            f"Submitted the marking of {submitted} expired dataset(s) of "
            f"{len(pids_by_group) - failed} owner group(s), {failed} group(s) failed"
        )
        log.info("==== Mark expired datasets finished ====")
