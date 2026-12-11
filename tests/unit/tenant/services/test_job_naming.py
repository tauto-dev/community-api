import pytest

from tenant.services.job_naming import JobNameBuilder, generate_job_name

pytestmark = pytest.mark.unit


class _FixedDateTime:
    @staticmethod
    def now():
        class _Now:
            @staticmethod
            def timestamp():
                return 1712345678

        return _Now()


def test_job_name_builder_normalizes_spaces_and_case():
    builder = JobNameBuilder(play_name="My Play Name", timestamp=123)

    assert builder.build() == "job-myplayname-123"


def test_generate_job_name_uses_current_timestamp(mocker):
    mocker.patch("tenant.services.job_naming.datetime", _FixedDateTime)

    assert generate_job_name("Deploy App") == "job-deployapp-1712345678"
