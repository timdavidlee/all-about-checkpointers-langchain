"""Deterministic stand-in for a text-to-SQL model. Shared by both variants.

Not the subject of the scenario. A real model would go here — the checkpointing
behavior downstream is identical either way. Kept deterministic so both variants
produce byte-identical SQL and the two checkpoint traces stay comparable.

Swapping in a real model:

    # DAG variant — inside plan()
    from langchain.chat_models import init_chat_model
    model = init_chat_model("claude-opus-5", model_provider="anthropic")
    sql = model.invoke(f"Write SQLite SQL for: {question}\\nSchema: {SCHEMA}").text

    # Agent variant — pass the model straight to create_agent
    create_agent("anthropic:claude-opus-5", tools=[run_sql], ...)

Needs `langchain-anthropic` and an API key. Left out of the default path so both
run with no setup.
"""

# Not every question is a SQL question. A clock lookup goes to `clock.py`
# instead — a second tool returning JSON rather than rows. Phrases are specific
# on purpose: `growth_check.py` pushes probe questions through the same router
# and must not trip it.
CLOCK_KEYWORDS = ("today's date", "time zone", "timezone", "what time")


def is_clock_question(question: str) -> bool:
    """True when the question wants the clock, not the orders table."""
    lowered = question.lower()
    return any(k in lowered for k in CLOCK_KEYWORDS)


SCHEMA = (
    "orders(id, region, product, amount, order_date, ship_days, promised_days)"
)

PLANS = {
    "region": (
        "SELECT region, ROUND(SUM(amount), 2) AS total\n"
        "FROM orders WHERE order_date LIKE '2024%'\n"
        "GROUP BY region ORDER BY total DESC"
    ),
    "product": (
        "SELECT product, ROUND(SUM(amount), 2) AS revenue\n"
        "FROM orders GROUP BY product ORDER BY revenue DESC LIMIT 1"
    ),
    "late": (
        "SELECT COUNT(*) AS late_orders\n"
        "FROM orders WHERE ship_days > promised_days"
    ),
}


def plan_sql(question: str) -> str:
    """Question -> SQL. First keyword match wins."""
    lowered = question.lower()
    for keyword, sql in PLANS.items():
        if keyword in lowered:
            return sql
    return "SELECT 'no plan for that question' AS answer"
