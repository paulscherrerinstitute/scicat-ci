import json
from datetime import datetime, timezone
from unittest.mock import Mock


class FixturesJobs:

    job_id = "job1"

    creation_time = datetime(2026, 5, 24, tzinfo=timezone.utc)

    dataset_pids = ["pid1", "pid2"]

    @staticmethod
    def raw_job(
        job_result_object=None,
        creation_time=None,
        job_id=None,
        dataset_pids=None,
        deletion_code="EXPIRED",
        retention_time="3M",
        reason=None,
    ):
        pids = dataset_pids if dataset_pids is not None else FixturesJobs.dataset_pids
        return Mock(
            id=job_id or FixturesJobs.job_id,
            dataset_list=[Mock(pid=pid) for pid in pids],
            job_params={
                **(
                    {"deletionCode": deletion_code} if deletion_code is not None else {}
                ),
                **(
                    {"retentionTime": retention_time}
                    if retention_time is not None
                    else {}
                ),
                **({"reason": reason} if reason is not None else {}),
            },
            job_result_object=(
                job_result_object if job_result_object is not None else {}
            ),
            creation_time=creation_time or FixturesJobs.creation_time,
        )

    @staticmethod
    def datasets(owner_group_by_pid, proposal_ids_by_pid=None):
        """Datasets of the given owner groups, linked to the proposals in `proposal_ids_by_pid` (none by default)."""
        return [
            Mock(
                pid=pid,
                owner_group=owner_group,
                proposal_ids=(proposal_ids_by_pid or {}).get(pid, []),
            )
            for pid, owner_group in owner_group_by_pid.items()
        ]

    @staticmethod
    def dataset_pages(*owner_group_by_pid_pages, proposal_ids_by_pid=None):
        """Successive find_all responses: each given page, then an empty one."""
        return [
            FixturesJobs.datasets(page, proposal_ids_by_pid)
            for page in owner_group_by_pid_pages
        ] + [[]]

    @staticmethod
    def proposal(proposal_id, title=None, first=None, last=None, email=None):
        """A raw v3 proposal, with only the given fields."""
        fields = {
            "title": title,
            "pi_firstname": first,
            "pi_lastname": last,
            "pi_email": email,
        }
        return {
            "proposalId": proposal_id,
            **{k: v for k, v in fields.items() if v is not None},
        }

    @staticmethod
    def proposals_response(*proposals):
        """A raw proposals find_all response."""
        return Mock(status=200, data=json.dumps(list(proposals)).encode())
