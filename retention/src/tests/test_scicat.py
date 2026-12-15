import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import ANY, Mock, call, patch

import pytest
from dateutil.relativedelta import relativedelta

import scicat

from .fixtures.mocked_data import FixturesJobs


class TestSciCatAuth:

    scicat_auth = scicat.SciCatAuth("test_user", "test_password", "http://scicat")

    def test_init(self):
        assert self.scicat_auth.username == "test_user"
        assert self.scicat_auth.password == "test_password"
        assert self.scicat_auth.url == "http://scicat"

    @patch(
        "scicat.AuthApi.auth_controller_login_v3",
        return_value=Mock(access_token="test_token"),
        autospec=True,
    )
    def test__get_scicat_token(self, mock_user_login):
        access_token = self.scicat_auth._get_scicat_token()
        assert access_token == "test_token"
        mock_user_login.assert_called_once_with(
            ANY, {"username": "test_user", "password": "test_password"}
        )

    @patch(
        "scicat.SciCatAuth._get_scicat_token", return_value="test_token", autospec=True
    )
    def test__set_scicat_token(self, _):
        self.scicat_auth._set_scicat_token()
        assert scicat.Configuration.get_default().host == "http://scicat"
        assert scicat.Configuration.get_default().access_token == "test_token"

    @patch.object(scicat.SciCatAuth, "_set_scicat_token", autospec=True)
    def test_authenticate(self, mock_set_token):
        self.scicat_auth.authenticate()
        mock_set_token.assert_called_once()

    @patch.dict(
        os.environ,
        {
            "SCICAT_ENDPOINT": "http://scicat",
            "SCICAT_USERNAME": "test_user",
            "SCICAT_PASSWORD": "test_password",
        },
    )
    def test_from_env(self):
        scicat_instance = scicat.SciCatAuth.from_env()
        assert scicat_instance.__dict__ == {
            "password": "test_password",
            "username": "test_user",
            "url": "http://scicat",
        }


class TestMarkedForDeletionJob:

    @pytest.fixture(autouse=True)
    def mock_reverts(self):
        """No revertMarkForDeletion job by default: the job keeps all its datasets."""
        with patch(
            "scicat.JobsApi.jobs_controller_find_all_v3",
            autospec=True,
            side_effect=[[]],
        ) as mock_find_reverts:
            yield mock_find_reverts

    @staticmethod
    def _closed(mock_update):
        """The closedReason the job was closed with, None if still open."""
        return mock_update.call_args[0][2]["jobResultObject"].get("closedReason")

    def test_id(self):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        assert job.id == FixturesJobs.job_id

    def test_dataset_pids(self):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        assert job.dataset_pids == FixturesJobs.dataset_pids

    @pytest.mark.parametrize(
        "retention_time, expected",
        [
            ["3M", 3],
            ["6d", 6],
            ["1Y", 1],
        ],
    )
    def test_retention_amount_reads_the_unit_from_the_object(
        self, retention_time, expected
    ):
        job = scicat.MarkedForDeletionJob(
            FixturesJobs.raw_job(retention_time=retention_time)
        )
        assert job.retention_amount == expected

    @pytest.mark.parametrize(
        "retention_time",
        [
            None,
            "",
            "3",
            "M",
            "3X",
            "2h",
            "10m",
            "45s",
            "-3M",
            "3.5M",
            " 3M",
            "3MM",
            {"value": 3, "unit": "M"},
        ],
    )
    def test_retention_amount_rejects_malformed_retention_time(self, retention_time):
        job = scicat.MarkedForDeletionJob(
            FixturesJobs.raw_job(retention_time=retention_time)
        )
        with pytest.raises(ValueError):
            job.retention_amount

    def test_expiry_date_uses_the_retention_time_unit(self):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job(retention_time="1Y"))
        assert job.expiry_date == FixturesJobs.creation_time + relativedelta(years=1)

    def test_expiry_day_is_the_utc_day(self):
        # 00:30 at UTC+1 is still the previous day in UTC
        creation_time = datetime(
            2026, 5, 24, 0, 30, tzinfo=timezone(timedelta(hours=1))
        )
        job = scicat.MarkedForDeletionJob(
            FixturesJobs.raw_job(creation_time=creation_time)
        )
        assert job.expiry_day == "2026-08-23"

    @staticmethod
    def _notification(owner_group, pids, expired, proposals=None):
        return {
            "type": "notification",
            "datasetList": [{"pid": pid, "files": []} for pid in pids],
            "jobParams": {
                "ownerGroup": owner_group,
                **({"proposals": proposals} if proposals else {}),
                "markedForDeletionJobId": FixturesJobs.job_id,
                "expiryDate": (FixturesJobs.creation_time + relativedelta(months=3))
                .date()
                .isoformat(),
                "expired": expired,
                "deletionCode": "EXPIRED",
            },
        }

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_advance_first_check_in(self, _, mock_update, mock_create):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        now = FixturesJobs.creation_time
        job.advance(now)
        mock_create.assert_called_once_with(
            ANY, self._notification("group1", ["pid1", "pid2"], expired=False)
        )
        mock_update.assert_called_once_with(
            ANY,
            FixturesJobs.job_id,
            {
                "jobResultObject": {
                    "lastVerifiedAt": now.isoformat(),
                    "verifiedAt": [now.isoformat()],
                },
            },
        )

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group2"}),
    )
    def test_advance_not_expired(self, mock_find_datasets, mock_update, mock_create):
        previous = FixturesJobs.creation_time.isoformat()
        job = scicat.MarkedForDeletionJob(
            FixturesJobs.raw_job(
                job_result_object={
                    "lastVerifiedAt": previous,
                    "verifiedAt": [previous],
                }
            )
        )
        now = FixturesJobs.creation_time + relativedelta(months=1)
        job.advance(now)
        _, kwargs = mock_find_datasets.call_args_list[0]
        # Only the datasets still marked for deletion are notified
        assert json.loads(kwargs["filter"]) == {
            "where": {
                "pid": {"$in": ["pid1", "pid2"]},
                "datasetlifecycle.archiveStatusMessage": "markedForDeletion",
            },
            "fields": ["pid", "ownerGroup", "proposalIds"],
            "limits": {"skip": 0, "limit": 100},
        }
        assert mock_create.call_args_list == [
            call(ANY, self._notification("group1", ["pid1"], expired=False)),
            call(ANY, self._notification("group2", ["pid2"], expired=False)),
        ]
        mock_update.assert_called_once_with(
            ANY,
            FixturesJobs.job_id,
            {
                "jobResultObject": {
                    "lastVerifiedAt": now.isoformat(),
                    "verifiedAt": [previous, now.isoformat()],
                },
            },
        )

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.ProposalsApi.proposals_controller_find_all_v3_without_preload_content",
        autospec=True,
        side_effect=[
            FixturesJobs.proposals_response(
                FixturesJobs.proposal(
                    "p1", " Beamtime ", "Ada", "Lovelace", " ada@psi.ch "
                ),
                FixturesJobs.proposal("p2"),
            ),
            FixturesJobs.proposals_response(),
        ],
    )
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages(
            {"pid1": "group1", "pid2": "group1", "pid3": "group2"},
            proposal_ids_by_pid={"pid1": ["p2", "p1"], "pid2": ["p1"], "pid3": ["p3"]},
        ),
    )
    def test_advance_not_expired_lists_the_proposals(
        self, _, mock_find_proposals, mock_update, mock_create
    ):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time)
        # One lookup for all the groups; p3 does not exist
        _, kwargs = mock_find_proposals.call_args_list[0]
        assert json.loads(kwargs["filters"]) == {
            "where": {"proposalId": {"$in": ["p1", "p2", "p3"]}},
            "limits": {"skip": 0, "limit": 100, "order": "proposalId:asc"},
        }
        assert mock_create.call_args_list == [
            call(
                ANY,
                self._notification(
                    "group1",
                    ["pid1", "pid2"],
                    expired=False,
                    proposals=[
                        {
                            "proposalId": "p1",
                            "title": "Beamtime",
                            "piName": "Ada Lovelace",
                        },
                        {"proposalId": "p2"},
                    ],
                ),
            ),
            # p3 not found: listed by id only
            call(
                ANY,
                self._notification(
                    "group2",
                    ["pid3"],
                    expired=False,
                    proposals=[{"proposalId": "p3"}],
                ),
            ),
        ]

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.ProposalsApi.proposals_controller_find_all_v3_without_preload_content",
        autospec=True,
        side_effect=RuntimeError("down"),
    )
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages(
            {"pid1": "group1"}, proposal_ids_by_pid={"pid1": ["p1"]}
        ),
    )
    def test_advance_lists_proposal_ids_if_lookup_fails(
        self, _, __, mock_update, mock_create
    ):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time)
        mock_create.assert_called_once_with(
            ANY,
            self._notification(
                "group1", ["pid1"], expired=False, proposals=[{"proposalId": "p1"}]
            ),
        )
        mock_update.assert_called_once()

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.ProposalsApi.proposals_controller_find_all_v3_without_preload_content",
        autospec=True,
    )
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1"}),
    )
    def test_advance_without_proposal_ids_no_lookup(
        self, _, mock_find_proposals, mock_update, mock_create
    ):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time)
        mock_find_proposals.assert_not_called()
        mock_create.assert_called_once_with(
            ANY, self._notification("group1", ["pid1"], expired=False)
        )

    @staticmethod
    def _delete(pids):
        return {
            "type": "delete",
            "datasetList": [{"pid": pid, "files": []} for pid in pids],
            "jobParams": {"deletionCode": "EXPIRED"},
        }

    # At expiry the datasets query runs twice: first for the owner groups to
    # notify, then for the datasets still marked for deletion.
    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages(
            {"pid1": "group1", "pid2": "group1"},
            proposal_ids_by_pid={"pid1": ["p1"], "pid2": ["p1"]},
        )
        + FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_advance_expires(self, mock_find_datasets, mock_update, mock_create):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        now = FixturesJobs.creation_time + relativedelta(months=3)
        with patch(
            "scicat.ProposalsApi.proposals_controller_find_all_v3_without_preload_content",
            autospec=True,
            side_effect=[
                FixturesJobs.proposals_response(FixturesJobs.proposal("p1")),
                FixturesJobs.proposals_response(),
            ],
        ):
            job.advance(now)
        # The expired notification also lists the proposals
        _, kwargs = mock_find_datasets.call_args_list[0]
        assert json.loads(kwargs["filter"])["fields"] == [
            "pid",
            "ownerGroup",
            "proposalIds",
        ]
        assert mock_create.call_args_list == [
            call(
                ANY,
                self._notification(
                    "group1",
                    ["pid1", "pid2"],
                    expired=True,
                    proposals=[{"proposalId": "p1"}],
                ),
            ),
            call(ANY, self._delete(["pid1", "pid2"])),
        ]
        _, kwargs = mock_find_datasets.call_args_list[2]
        assert json.loads(kwargs["filter"]) == {
            "where": {
                "pid": {"$in": ["pid1", "pid2"]},
                "datasetlifecycle.archiveStatusMessage": "markedForDeletion",
            },
            "fields": ["pid"],
            "limits": {"skip": 0, "limit": 100},
        }
        mock_update.assert_called_once_with(
            ANY,
            FixturesJobs.job_id,
            {
                "jobResultObject": {
                    "lastVerifiedAt": now.isoformat(),
                    "verifiedAt": [now.isoformat()],
                    "closedAt": now.isoformat(),
                    "closedReason": "expired",
                },
            },
        )

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"})
        + FixturesJobs.dataset_pages({"pid2": "group1"}),
    )
    def test_advance_expires_only_deletes_datasets_the_query_returns(
        self, _, mock_update, mock_create
    ):
        # pid1 is missing from the results — whether because it's no longer
        # markedForDeletion (restored) or gone entirely (deleted), the query
        # already excludes it; this service has no opinion on why.
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(
            FixturesJobs.creation_time + relativedelta(months=3),
        )
        assert mock_create.call_args_list[-1] == call(ANY, self._delete(["pid2"]))

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"})
        + [[]],
    )
    def test_advance_expires_skips_delete_job_when_none_still_marked(
        self, _, mock_update, mock_create
    ):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(
            FixturesJobs.creation_time + relativedelta(months=3),
        )
        assert mock_create.call_args_list == [
            call(ANY, self._notification("group1", ["pid1", "pid2"], expired=True)),
        ]
        assert self._closed(mock_update) == "expired"

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"})
        + FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_advance_does_not_record_expiry_if_delete_job_fails(
        self, _, mock_update, mock_create
    ):
        mock_create.side_effect = [Mock(), Exception("boom")]
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        with pytest.raises(Exception):
            job.advance(
                FixturesJobs.creation_time + relativedelta(months=3),
            )
        mock_update.assert_not_called()

    @patch("scicat.DATASETS_PAGE_LIMIT", 2)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages(
            {"pid1": "group1", "pid2": "group1"}, {"pid3": "group1"}
        ),
    )
    def test_still_marked_pids_paginates_across_multiple_pages(
        self, mock_find_datasets
    ):
        job = scicat.MarkedForDeletionJob(
            FixturesJobs.raw_job(dataset_pids=["pid1", "pid2", "pid3"])
        )

        assert job._still_marked_pids(["pid1", "pid2", "pid3"]) == [
            "pid1",
            "pid2",
            "pid3",
        ]
        skips = [
            json.loads(kwargs["filter"])["limits"]["skip"]
            for _, kwargs in mock_find_datasets.call_args_list
        ]
        assert skips == [0, 2, 4]

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({}),
    )
    def test_advance_records_check_in_when_none_still_marked(
        self, _, mock_update, mock_create
    ):
        # Only jobs Node-RED is done with are checked in, so none still
        # marked (e.g. flagging failed) is not a reason to retry: no email,
        # and the check-in is recorded, the job still open
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time)
        mock_create.assert_not_called()
        mock_update.assert_called_once()
        assert self._closed(mock_update) is None

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({}) + FixturesJobs.dataset_pages({}),
    )
    def test_advance_expires_when_none_still_marked(self, _, mock_update, mock_create):
        # At expiry the check-in is recorded anyway, so that the job is closed
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time + relativedelta(months=3))
        mock_create.assert_not_called()
        assert self._closed(mock_update) == "expired"

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1"}),
    )
    def test_advance_skips_missing_datasets(self, _, mock_update, mock_create):
        # Also covers the datasets no longer marked: the query leaves them out
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time)
        mock_create.assert_called_once_with(
            ANY, self._notification("group1", ["pid1"], expired=False)
        )
        mock_update.assert_called_once()

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_advance_does_not_record_check_in_if_notification_fails(
        self, _, mock_update, mock_create
    ):
        mock_create.side_effect = Exception("boom")
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        with pytest.raises(Exception):
            job.advance(FixturesJobs.creation_time)
        mock_update.assert_not_called()

    @patch("scicat.DATASETS_PAGE_LIMIT", 2)
    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages(
            {"pid1": "group1", "pid2": "group2"}, {"pid3": "group1"}
        ),
    )
    def test_advance_paginates_datasets(
        self, mock_find_datasets, mock_update, mock_create
    ):
        job = scicat.MarkedForDeletionJob(
            FixturesJobs.raw_job(dataset_pids=["pid1", "pid2", "pid3"])
        )
        job.advance(FixturesJobs.creation_time)
        skips = [
            json.loads(kwargs["filter"])["limits"]["skip"]
            for _, kwargs in mock_find_datasets.call_args_list
        ]
        assert skips == [0, 2, 4]
        assert mock_create.call_args_list == [
            call(ANY, self._notification("group1", ["pid1", "pid3"], expired=False)),
            call(ANY, self._notification("group2", ["pid2"], expired=False)),
        ]

    @patch("scicat.DATASETS_MAX_ITERATIONS", 2)
    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        return_value=FixturesJobs.datasets({"pid1": "group1"}),
    )
    def test_advance_raises_after_max_dataset_pages(self, _, mock_update, mock_create):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        with pytest.raises(RuntimeError):
            job.advance(FixturesJobs.creation_time)
        mock_create.assert_not_called()
        mock_update.assert_not_called()

    def test_deletion_code(self):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job(deletion_code="REMOVED"))
        assert job.deletion_code == "REMOVED"

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"})
        + FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_advance_forwards_the_deletion_code(self, _, mock_update, mock_create):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job(deletion_code="REMOVED"))
        job.advance(
            FixturesJobs.creation_time + relativedelta(months=3),
        )
        notification, delete = [args[1] for args, _ in mock_create.call_args_list]
        assert notification["jobParams"]["deletionCode"] == "REMOVED"
        assert delete["jobParams"] == {"deletionCode": "REMOVED"}

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_advance_raises_without_deletion_code(self, _, mock_update, mock_create):
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job(deletion_code=None))
        with pytest.raises(KeyError):
            job.advance(FixturesJobs.creation_time)
        mock_create.assert_not_called()
        mock_update.assert_not_called()

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1"}),
    )
    def test_advance_skips_datasets_reverted_since(
        self, mock_find_datasets, mock_update, mock_create, mock_reverts
    ):
        # pid2 was reverted after the job was created: it is dropped for
        # good, even if it is marked again later by another job
        mock_reverts.side_effect = [
            [FixturesJobs.raw_job(job_id="revert1", dataset_pids=["pid2", "pid9"])],
            [],
        ]
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time)

        _, kwargs = mock_reverts.call_args_list[0]
        assert json.loads(kwargs["filter"]) == {
            "where": {
                "type": "revertMarkForDeletion",
                "creationTime": {"gt": FixturesJobs.creation_time.isoformat()},
                "jobParams.datasetList.pid": {"inq": ["pid1", "pid2"]},
            },
            "fields": ["datasetList"],
            "limits": {"skip": 0, "limit": 100},
        }
        _, kwargs = mock_find_datasets.call_args_list[0]
        assert json.loads(kwargs["filter"])["where"]["pid"] == {"$in": ["pid1"]}
        mock_create.assert_called_once_with(
            ANY, self._notification("group1", ["pid1"], expired=False)
        )
        mock_update.assert_called_once()

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1"})
        + FixturesJobs.dataset_pages({"pid1": "group1"}),
    )
    def test_advance_expires_only_deletes_datasets_not_reverted(
        self, mock_find_datasets, mock_update, mock_create, mock_reverts
    ):
        mock_reverts.side_effect = [
            [FixturesJobs.raw_job(job_id="revert1", dataset_pids=["pid2"])],
            [],
        ]
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time + relativedelta(months=3))

        _, kwargs = mock_find_datasets.call_args_list[-1]
        assert json.loads(kwargs["filter"])["where"]["pid"] == {"$in": ["pid1"]}
        assert mock_create.call_args_list == [
            call(ANY, self._notification("group1", ["pid1"], expired=True)),
            call(ANY, self._delete(["pid1"])),
        ]
        assert self._closed(mock_update) == "expired"

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch("scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4", autospec=True)
    def test_advance_all_datasets_reverted(
        self, mock_find_datasets, mock_update, mock_create, mock_reverts
    ):
        # Nothing left: no dataset query and no notification, but the
        # check-in is recorded and the job closed, so that it is never due
        # again
        mock_reverts.side_effect = [
            [FixturesJobs.raw_job(job_id="revert1", dataset_pids=["pid1", "pid2"])],
            [],
        ]
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        now = FixturesJobs.creation_time
        job.advance(now)
        mock_find_datasets.assert_not_called()
        mock_create.assert_not_called()
        mock_update.assert_called_once_with(
            ANY,
            FixturesJobs.job_id,
            {
                "jobResultObject": {
                    "lastVerifiedAt": now.isoformat(),
                    "verifiedAt": [now.isoformat()],
                    "closedAt": now.isoformat(),
                    "closedReason": "allReverted",
                },
            },
        )

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch("scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4", autospec=True)
    def test_advance_all_reverted_at_expiry(
        self, mock_find_datasets, mock_update, mock_create, mock_reverts
    ):
        # All reverted rather than expired: there is nothing to delete
        mock_reverts.side_effect = [
            [FixturesJobs.raw_job(job_id="revert1", dataset_pids=["pid1", "pid2"])],
            [],
        ]
        job = scicat.MarkedForDeletionJob(FixturesJobs.raw_job())
        job.advance(FixturesJobs.creation_time + relativedelta(months=3))
        mock_find_datasets.assert_not_called()
        mock_create.assert_not_called()
        assert self._closed(mock_update) == "allReverted"


class TestMarkedForDeletionJobsRepository:

    @patch("scicat.JobsApi.jobs_controller_find_all_v3", autospec=True)
    def test_due_jobs(self, mock_find_all):
        raw_job = FixturesJobs.raw_job()
        mock_find_all.side_effect = [[raw_job], []]
        now = FixturesJobs.creation_time + relativedelta(months=2)

        jobs = list(scicat.MarkedForDeletionJobsRepository().due_jobs(now))

        assert len(jobs) == 1
        assert isinstance(jobs[0], scicat.MarkedForDeletionJob)
        assert jobs[0].id == FixturesJobs.job_id

        _, kwargs = mock_find_all.call_args_list[0]
        assert json.loads(kwargs["filter"]) == {
            "where": {
                "type": "markedForDeletion",
                # Only once Node-RED is done flagging, until closed
                "jobStatusMessage": {
                    "inq": ["finishedSuccessful", "finishedUnsuccessful"]
                },
                "jobResultObject.closedAt": None,
                "datasetList": {"neq": []},
                "or": [
                    {"jobResultObject.verifiedAt": None},
                    {
                        "jobResultObject.lastVerifiedAt": {
                            "lte": (now - relativedelta(months=1)).isoformat()
                        }
                    },
                ],
            },
            "fields": [
                "id",
                "datasetList",
                "jobParams.deletionCode",
                "jobParams.retentionTime",
                "jobResultObject",
                "creationTime",
            ],
            "limits": {"skip": 0, "limit": 100},
        }

    @patch("scicat.JobsApi.jobs_controller_find_all_v3", autospec=True)
    def test_due_jobs_paginates_across_multiple_pages(self, mock_find_all):
        page1 = [
            FixturesJobs.raw_job(job_id="job1"),
            FixturesJobs.raw_job(job_id="job2"),
        ]
        page2 = [FixturesJobs.raw_job(job_id="job3")]
        mock_find_all.side_effect = [page1, page2, []]
        now = FixturesJobs.creation_time + relativedelta(months=2)

        repository = scicat.MarkedForDeletionJobsRepository()
        repository.page_limit = 2
        jobs = repository.due_jobs(now)

        assert [job.id for job in jobs] == ["job1", "job2", "job3"]
        assert mock_find_all.call_count == 3
        skips = [
            json.loads(kwargs["filter"])["limits"]["skip"]
            for _, kwargs in mock_find_all.call_args_list
        ]
        assert skips == [0, 2, 4]

    @patch("scicat.JobsApi.jobs_controller_find_all_v3", autospec=True)
    def test_due_jobs_fetches_pages_lazily(self, mock_find_all):
        page1 = [
            FixturesJobs.raw_job(job_id="job1"),
            FixturesJobs.raw_job(job_id="job2"),
        ]
        page2 = [FixturesJobs.raw_job(job_id="job3")]
        mock_find_all.side_effect = [page1, page2, []]
        now = FixturesJobs.creation_time + relativedelta(months=2)

        repository = scicat.MarkedForDeletionJobsRepository()
        repository.page_limit = 2
        jobs = repository.due_jobs(now)

        assert next(jobs).id == "job1"
        assert mock_find_all.call_count == 1
        assert next(jobs).id == "job2"
        assert mock_find_all.call_count == 1
        assert next(jobs).id == "job3"
        assert mock_find_all.call_count == 2

    @patch("scicat.JobsApi.jobs_controller_find_all_v3", autospec=True)
    def test_due_jobs_raises_after_max_iterations(self, mock_find_all):
        mock_find_all.return_value = [FixturesJobs.raw_job()]
        now = FixturesJobs.creation_time + relativedelta(months=2)

        repository = scicat.MarkedForDeletionJobsRepository()
        repository.max_iterations = 3

        with pytest.raises(RuntimeError):
            list(repository.due_jobs(now))
        assert mock_find_all.call_count == 3


class TestRevertMarkForDeletionJob:

    @staticmethod
    def _notification(owner_group, pids, reason=None):
        return {
            "type": "notification",
            "datasetList": [{"pid": pid, "files": []} for pid in pids],
            "jobParams": {
                "ownerGroup": owner_group,
                "revertMarkForDeletionJobId": FixturesJobs.job_id,
                "reverted": True,
                **({"reason": reason} if reason is not None else {}),
            },
        }

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group2"}),
    )
    def test_notify(self, mock_find_datasets, mock_update, mock_create):
        job = scicat.RevertMarkForDeletionJob(
            FixturesJobs.raw_job(job_result_object={}, reason=["Still needed"])
        )
        now = FixturesJobs.creation_time
        job.notify(now)
        # Only the datasets actually restored, i.e. no longer marked
        _, kwargs = mock_find_datasets.call_args_list[0]
        assert json.loads(kwargs["filter"])["where"] == {
            "pid": {"$in": ["pid1", "pid2"]},
            "datasetlifecycle.archiveStatusMessage": {"$ne": "markedForDeletion"},
        }
        assert mock_create.call_args_list == [
            call(ANY, self._notification("group1", ["pid1"], "Still needed")),
            call(ANY, self._notification("group2", ["pid2"], "Still needed")),
        ]
        mock_update.assert_called_once_with(
            ANY,
            FixturesJobs.job_id,
            {"jobResultObject": {"lastVerifiedAt": now.isoformat()}},
        )

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1"}),
    )
    def test_notify_only_restored_datasets(self, _, mock_update, mock_create):
        # A partly failed revert: pid2 is still marked, so the query leaves
        # it out and only pid1's owners are told it is cancelled
        job = scicat.RevertMarkForDeletionJob(
            FixturesJobs.raw_job(job_result_object={})
        )
        job.notify(FixturesJobs.creation_time)
        mock_create.assert_called_once_with(ANY, self._notification("group1", ["pid1"]))
        mock_update.assert_called_once()

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({}),
    )
    def test_notify_records_when_none_restored(self, _, mock_update, mock_create):
        # A fully failed revert: nothing to send, but recorded, so that it is
        # not fetched again
        job = scicat.RevertMarkForDeletionJob(
            FixturesJobs.raw_job(job_result_object={})
        )
        now = FixturesJobs.creation_time
        job.notify(now)
        mock_create.assert_not_called()
        mock_update.assert_called_once_with(
            ANY,
            FixturesJobs.job_id,
            {"jobResultObject": {"lastVerifiedAt": now.isoformat()}},
        )

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    @patch("scicat.JobsApi.jobs_controller_update_v3", autospec=True)
    @patch(
        "scicat.DatasetsV4Api.datasets_v4_controller_find_all_v4",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1", "pid2": "group1"}),
    )
    def test_notify_does_not_record_if_notification_fails(
        self, _, mock_update, mock_create
    ):
        mock_create.side_effect = Exception("boom")
        job = scicat.RevertMarkForDeletionJob(
            FixturesJobs.raw_job(job_result_object={})
        )
        with pytest.raises(Exception):
            job.notify(FixturesJobs.creation_time)
        mock_update.assert_not_called()

    @pytest.mark.parametrize(
        "reason, expected",
        [
            (["Still needed"], "Still needed"),
            (["a", "b"], "a\nb"),
            # Jobs created before the reason was required
            (None, None),
            ([], None),
        ],
    )
    def test_reason(self, reason, expected):
        job = scicat.RevertMarkForDeletionJob(FixturesJobs.raw_job(reason=reason))
        assert job.reason == expected


class TestRevertMarkForDeletionJobsRepository:

    @patch("scicat.JobsApi.jobs_controller_find_all_v3", autospec=True)
    def test_unnotified_jobs(self, mock_find_all):
        mock_find_all.side_effect = [[FixturesJobs.raw_job()], []]

        jobs = list(scicat.RevertMarkForDeletionJobsRepository().unnotified_jobs())

        assert len(jobs) == 1
        assert isinstance(jobs[0], scicat.RevertMarkForDeletionJob)
        assert jobs[0].id == FixturesJobs.job_id
        _, kwargs = mock_find_all.call_args_list[0]
        assert json.loads(kwargs["filter"]) == {
            "where": {
                "type": "revertMarkForDeletion",
                # Only once Node-RED is done restoring, fully or partly
                "jobStatusMessage": {
                    "inq": ["finishedSuccessful", "finishedUnsuccessful"]
                },
                "datasetList": {"neq": []},
                "jobResultObject.lastVerifiedAt": None,
            },
            "fields": ["id", "datasetList", "jobParams.reason", "jobResultObject"],
            "limits": {"skip": 0, "limit": 100},
        }


class TestProposalsRepository:

    @patch("scicat.PROPOSALS_PER_QUERY", 2)
    @patch(
        "scicat.ProposalsApi.proposals_controller_find_all_v3_without_preload_content",
        autospec=True,
        side_effect=[
            FixturesJobs.proposals_response(FixturesJobs.proposal("p1")),
            FixturesJobs.proposals_response(),
            FixturesJobs.proposals_response(FixturesJobs.proposal("p3")),
            FixturesJobs.proposals_response(),
        ],
    )
    def test_proposals_by_id_in_chunks(self, mock_find_proposals):
        proposals = scicat.ProposalsRepository().proposals_by_id(
            ["p3", "p1", "p2", "p1"]
        )
        assert set(proposals) == {"p1", "p3"}
        ids = [
            json.loads(kwargs["filters"])["where"]["proposalId"]["$in"]
            for _, kwargs in mock_find_proposals.call_args_list
        ]
        assert ids == [["p1", "p2"], ["p1", "p2"], ["p3"], ["p3"]]


class TestFindRawProposals:

    @patch(
        "scicat.ProposalsApi.proposals_controller_find_all_v3_without_preload_content",
        autospec=True,
        return_value=Mock(status=403, data=b"{}"),
    )
    def test_raises_on_http_error(self, _):
        with pytest.raises(RuntimeError):
            scicat._find_raw_proposals("{}")


class TestExpiredDatasetsRepository:

    @patch(
        "scicat.DatasetsApi.datasets_controller_find_all_v3",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages(
            {"pid1": "group1", "pid2": "group2"}, {"pid3": "group1"}
        ),
    )
    def test_expired_pids_by_owner_group(self, mock_find_datasets):
        now = FixturesJobs.creation_time
        repository = scicat.ExpiredDatasetsRepository()
        repository.page_limit = 2

        assert repository.expired_pids_by_owner_group(now) == {
            "group1": ["pid1", "pid3"],
            "group2": ["pid2"],
        }
        _, kwargs = mock_find_datasets.call_args_list[0]
        filter_ = json.loads(kwargs["filter"])
        assert filter_["where"] == {
            "isPublished": False,
            "datasetlifecycle.retrievable": True,
            "datasetlifecycle.archiveRetentionTime": {"lte": now.isoformat()},
            "datasetlifecycle.archiveStatusMessage": {"nin": ["markedForDeletion"]},
            "datasetlifecycle.storageLocation": {"inq": ["PSI", "", None]},
            "proposalIds.0": {"nin": [None, ""]},
            "type": {"inq": ["raw", "derived"]},
        }
        assert {"pid", "ownerGroup"} <= set(filter_["fields"])
        skips = [
            json.loads(kwargs["filter"])["limits"]["skip"]
            for _, kwargs in mock_find_datasets.call_args_list
        ]
        assert skips == [0, 2, 4]

    @patch(
        "scicat.DatasetsApi.datasets_controller_find_all_v3",
        autospec=True,
        side_effect=FixturesJobs.dataset_pages({"pid1": "group1"}),
    )
    def test_expired_pids_without_cap_is_unordered(self, mock_find_datasets):
        scicat.ExpiredDatasetsRepository().expired_pids_by_owner_group(
            FixturesJobs.creation_time
        )

        _, kwargs = mock_find_datasets.call_args_list[0]
        filter_ = json.loads(kwargs["filter"])
        assert "order" not in filter_["limits"]
        assert "datasetlifecycle.archiveRetentionTime" not in filter_["fields"]

    @patch(
        "scicat.DatasetsApi.datasets_controller_find_all_v3",
        autospec=True,
    )
    def test_expired_pids_without_cap_returns_all(self, mock_find_datasets):
        mock_find_datasets.side_effect = FixturesJobs.dataset_pages(
            {"pid1": "group1", "pid2": "group2"},
            {"pid3": "group1", "pid4": "group2"},
            {"pid5": "group1"},
        )
        repository = scicat.ExpiredDatasetsRepository()
        repository.page_limit = 2

        assert repository.expired_pids_by_owner_group(FixturesJobs.creation_time) == {
            "group1": ["pid1", "pid3", "pid5"],
            "group2": ["pid2", "pid4"],
        }
        assert mock_find_datasets.call_count == 4

    @patch("scicat.log")
    @patch(
        "scicat.DatasetsApi.datasets_controller_find_all_v3",
        autospec=True,
    )
    def test_expired_pids_cap_is_one_ordered_request(
        self, mock_find_datasets, mock_log
    ):
        # The server returns the oldest first; the cap may cut a group
        mock_find_datasets.return_value = FixturesJobs.datasets(
            {"pid1": "group1", "pid2": "group2", "pid3": "group1"}
        )

        assert scicat.ExpiredDatasetsRepository().expired_pids_by_owner_group(
            FixturesJobs.creation_time, max_datasets=3
        ) == {"group1": ["pid1", "pid3"], "group2": ["pid2"]}
        mock_find_datasets.assert_called_once()
        _, kwargs = mock_find_datasets.call_args
        filter_ = json.loads(kwargs["filter"])
        assert filter_["limits"] == {
            "skip": 0,
            "limit": 3,
            "order": "datasetlifecycle.archiveRetentionTime:asc",
        }
        # Projected before sorting: the sort field must be kept
        assert "datasetlifecycle.archiveRetentionTime" in filter_["fields"]
        assert filter_["where"]["proposalIds.0"] == {"nin": [None, ""]}
        mock_log.info.assert_any_call(
            "Cap of 3 expired dataset(s) reached, any others are left for later runs"
        )

    @patch("scicat.log")
    @patch(
        "scicat.DatasetsApi.datasets_controller_find_all_v3",
        autospec=True,
        return_value=FixturesJobs.datasets({"pid1": "group1"}),
    )
    def test_expired_pids_under_the_cap_returns_all(self, _, mock_log):
        assert scicat.ExpiredDatasetsRepository().expired_pids_by_owner_group(
            FixturesJobs.creation_time, max_datasets=3
        ) == {"group1": ["pid1"]}
        assert not any("Cap of" in str(c) for c in mock_log.info.call_args_list)


class TestMaxDatasetsFromEnv:

    @pytest.mark.parametrize("value", [None, "", "  "])
    def test_unset_or_empty_is_no_cap(self, value):
        with patch.dict(os.environ):
            os.environ.pop("CAP", None)
            if value is not None:
                os.environ["CAP"] = value
            assert scicat.max_datasets_from_env("CAP") is None

    def test_positive_integer(self):
        with patch.dict(os.environ, {"CAP": "50"}):
            assert scicat.max_datasets_from_env("CAP") == 50

    @pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", "1e3"])
    def test_rejects_non_positive_integers(self, value):
        with patch.dict(os.environ, {"CAP": value}):
            with pytest.raises(ValueError, match="CAP"):
                scicat.max_datasets_from_env("CAP")


class TestSubmitExpiredMarkedForDeletion:

    @staticmethod
    def _marked_for_deletion(pids):
        return {
            "type": "markedForDeletion",
            "datasetList": [{"pid": pid, "files": []} for pid in pids],
            "jobParams": {
                "ownerGroup": "group1",
                "deletionCode": "EXPIRED",
                "retentionTime": "3M",
            },
        }

    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    def test_submits_one_job(self, mock_create):
        scicat.submit_expired_marked_for_deletion("group1", ["pid1", "pid2"], "3M")
        mock_create.assert_called_once_with(
            ANY, self._marked_for_deletion(["pid1", "pid2"])
        )

    @patch("scicat.MARK_MAX_DATASETS_PER_JOB", 2)
    @patch("scicat.JobsApi.jobs_controller_create_v3", autospec=True)
    def test_splits_large_groups_into_chunks(self, mock_create):
        scicat.submit_expired_marked_for_deletion(
            "group1", ["pid1", "pid2", "pid3"], "3M"
        )
        assert mock_create.call_args_list == [
            call(ANY, self._marked_for_deletion(["pid1", "pid2"])),
            call(ANY, self._marked_for_deletion(["pid3"])),
        ]
