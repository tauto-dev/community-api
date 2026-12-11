"""Dashboard statistics response schemas."""

from pydantic import Field

from shared.web.schemas import ResponseModel


class EntityCounts(ResponseModel):
    projects: int
    credentials: int
    hosts: int
    inventories: int
    plays: int
    runs: int
    users: int


class DailyCompleted(ResponseModel):
    date: str
    failed: int
    succeed: int


class RunBreakdown(ResponseModel):
    byStatus: dict[str, int] = Field(description="Raw run status -> count, all time.")
    dailyCompleted: list[DailyCompleted]


class ExecutionTime(ResponseModel):
    total_seconds: float
    tauto_seconds: float
    customer_seconds: float
    average_seconds: float
    average_queue_seconds: float


class StatisticsOut(ResponseModel):
    counts: EntityCounts
    runs: RunBreakdown
    execution_time: ExecutionTime


class MetricsSummary(ExecutionTime):
    median_seconds: float
    p95_seconds: float
    run_count: int


class MetricsPoint(ResponseModel):
    period: str
    total_seconds: float
    tauto_seconds: float
    customer_seconds: float
    playbook_seconds: float = Field(
        description="Pure ansible-playbook wall-time for the period (excludes setup, "
        "provisioning and queue) — the same figure billing meters."
    )
    run_count: int = Field(
        description="All runs in the period, including in-progress ones with no duration yet."
    )
    duration_run_count: int = Field(
        description="Finished runs with a duration: the correct denominator for the average "
        "(total_seconds / duration_run_count). run_count would understate it."
    )


class TopRun(ResponseModel):
    name: str
    duration_seconds: float | None = None
    execution_target: str | None = None
    runner_name: str | None = None
    status: str = ""
    runnedAt: str


class ExecutionMetricsResponse(ResponseModel):
    summary: MetricsSummary
    time_series: list[MetricsPoint]
    top_runs: list[TopRun]
    runners: list[str] = Field(
        default_factory=list,
        description="Runner names with runs in the date range — the runner filter's options",
    )


class DistributionItem(ResponseModel):
    label: str | None = None
    count: int
    total_duration_seconds: float


class FlowLink(ResponseModel):
    source: str
    target: str
    value: int


class RunFlowResponse(ResponseModel):
    links: list[FlowLink]
