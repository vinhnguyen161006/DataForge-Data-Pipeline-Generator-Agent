"""Names of the queued jobs, shared by the code that enqueues and the workers that run them."""

PROFILE_JOB_KIND = "profile"
DBT_BUILD_JOB_KIND = "dbt_build"
BENCHMARK_JOB_KIND = "rewrite_benchmark"
PUBLISH_JOB_KIND = "publish"
SCHEDULED_PUBLISH_JOB_KIND = "scheduled_publish"
DASHBOARD_JOB_KIND = "metabase_sync"
