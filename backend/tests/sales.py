"""A tiny two-table pipeline: approved design, generated models and the matching CSV batch."""

from app.agents.schemas import (
    CardSpec,
    CleaningRule,
    Constraint,
    DashboardRequirements,
    DataDesign,
    DimensionTable,
    FactTable,
    GeneratedFile,
    KeyDefinition,
    MetricDefinition,
    RelationshipDefinition,
    UpdatePolicy,
)

WHY = "Requested by the business"

SALES_CSV: dict[str, str | bytes] = {
    "customers.csv": "customer_id,city\n00001,Hue\n00002,Hanoi\n",
    "orders.csv": (
        "order_id,customer_id,order_date,amount\n"
        "1,00001,2026-01-05,10.50\n"
        "2,00001,2026-01-06,20.00\n"
        "3,00002,2026-01-06,5.25\n"
        "4,,2026-01-07,99.00\n"
    ),
}

SILVER_CUSTOMERS = """{{ config(materialized='table') }}

SELECT customer_id, city FROM {{ ref('bronze_customers') }}
"""

SILVER_ORDERS = """{{ config(materialized='table') }}

SELECT
    CAST(order_id AS INTEGER) AS order_id,
    customer_id,
    CAST(order_date AS DATE) AS order_date,
    CAST(amount AS DECIMAL(12, 2)) AS amount
FROM {{ ref('bronze_orders') }}
WHERE customer_id IS NOT NULL
"""

QUARANTINE_ORDERS = """{{ config(materialized='table') }}

SELECT *, 'missing customer_id' AS reason
FROM {{ ref('bronze_orders') }}
WHERE customer_id IS NULL
"""

DIM_CUSTOMER = """{{ config(materialized='table') }}

SELECT customer_id, city FROM {{ ref('silver_customers') }}
"""

FCT_ORDERS = """{{ config(materialized='table') }}

SELECT o.order_id, o.customer_id, o.order_date, o.amount
FROM {{ ref('silver_orders') }} AS o
"""


def sales_files() -> list[GeneratedFile]:
    return [
        GeneratedFile(path=path, content=content)
        for path, content in {
            "models/silver/silver_customers.sql": SILVER_CUSTOMERS,
            "models/silver/silver_orders.sql": SILVER_ORDERS,
            "models/silver/quarantine_orders.sql": QUARANTINE_ORDERS,
            "models/mart/dim_customer.sql": DIM_CUSTOMER,
            "models/mart/fct_orders.sql": FCT_ORDERS,
        }.items()
    ]


def sales_design() -> DataDesign:
    return DataDesign(
        facts=[
            FactTable(
                name="fct_orders",
                grain="one order",
                source_tables=["orders"],
                measures=["amount"],
                dimension_keys=["customer_id"],
                rationale=WHY,
            )
        ],
        dimensions=[
            DimensionTable(
                name="dim_customer",
                business_key=["customer_id"],
                source_table="customers",
                attributes=["city"],
                rationale=WHY,
            )
        ],
        keys=[
            KeyDefinition(table="orders", columns=["order_id"], kind="primary", rationale=WHY),
            KeyDefinition(
                table="customers", columns=["customer_id"], kind="business", rationale=WHY
            ),
        ],
        relationships=[
            RelationshipDefinition(
                child_table="fct_orders",
                child_columns=["customer_id"],
                parent_table="dim_customer",
                parent_columns=["customer_id"],
                cardinality="many_to_one",
                rationale=WHY,
            )
        ],
        metrics=[
            MetricDefinition(
                name="revenue",
                definition="Order amount before refunds",
                expression="sum(amount)",
                fact_table="fct_orders",
                rationale=WHY,
            )
        ],
        cleaning_rules=[
            CleaningRule(
                table="orders",
                columns=["customer_id"],
                condition="customer_id IS NULL",
                action="quarantine",
                rationale=WHY,
            ),
            CleaningRule(
                table="fct_orders",
                columns=["amount"],
                condition="amount < 0",
                action="fail_pipeline",
                rationale=WHY,
            ),
        ],
        update_policy=UpdatePolicy(required_files=sorted(SALES_CSV), rationale=WHY),
        dashboard=DashboardRequirements(
            metrics=["revenue"],
            dimensions=["order_date", "city"],
            filters=["city"],
            cards=[
                CardSpec(key="revenue_total", title="Revenue", type="kpi", metric="revenue"),
                CardSpec(
                    key="revenue_by_day",
                    title="Revenue by day",
                    type="line",
                    metric="revenue",
                    dimension="order_date",
                ),
                CardSpec(
                    key="revenue_by_city",
                    title="Revenue by city",
                    type="bar",
                    metric="revenue",
                    dimension="city",
                ),
            ],
            rationale=WHY,
        ),
        constraints=[
            Constraint(layer="silver", model="orders", columns=["order_id"], kind="unique"),
            Constraint(layer="mart", model="fct_orders", columns=["order_id"], kind="unique"),
            Constraint(layer="mart", model="fct_orders", columns=["customer_id"], kind="not_null"),
            Constraint(
                layer="mart",
                model="fct_orders",
                columns=["customer_id"],
                kind="relationship",
                params={"to_model": "dim_customer", "to_columns": ["customer_id"]},
            ),
            Constraint(
                layer="mart",
                model="dim_customer",
                columns=["city"],
                kind="accepted_values",
                params={"values": ["Hue", "Hanoi"]},
            ),
            Constraint(
                layer="mart",
                model="fct_orders",
                columns=[],
                kind="expression",
                params={"expression": "amount >= 0"},
            ),
        ],
    )
