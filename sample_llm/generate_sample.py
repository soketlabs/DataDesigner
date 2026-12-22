"""Generate a sample dataset with Data Designer using an OpenAI-compatible LLM endpoint.

Covers every column type usable with a chat-only LLM:
  sampler (all sampler types except PERSON/Nemotron which needs a dataset download),
  seed-dataset, expression, llm-text, llm-code, llm-structured, llm-judge,
  validation (code + local callable), custom.
Embedding and image columns are skipped: the target model is assumed to be chat-only.

Run:  LLM_ENDPOINT=http://host:port/v1 LLM_MODEL=<model-id> .venv-sample/bin/python sample_llm/generate_sample.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

import data_designer.config as dd
from data_designer.interface import DataDesigner

OUT_DIR = Path(__file__).parent
ENDPOINT = os.environ["LLM_ENDPOINT"]  # OpenAI-compatible base URL, e.g. http://host:port/v1
MODEL = os.environ["LLM_MODEL"]  # model id served at ENDPOINT
API_KEY = os.environ.get("LLM_API_KEY", "EMPTY")
NUM_RECORDS = 5

provider = dd.ModelProvider(name="cluster-llm", endpoint=ENDPOINT, provider_type="openai", api_key=API_KEY)
llm = dd.ModelConfig(
    alias="llm",
    model=MODEL,
    provider="cluster-llm",
    inference_parameters=dd.ChatCompletionInferenceParams(
        temperature=0.8, top_p=0.95, max_tokens=4096, max_parallel_requests=4, timeout=600
    ),
)

builder = dd.DataDesignerConfigBuilder(model_configs=[llm])

# ---------------- Seed dataset (seed-dataset columns) ----------------
seed_df = pd.DataFrame(
    {
        "seed_topic": ["binary search", "rate limiting", "CSV parsing", "LRU cache", "retry with backoff"],
        "seed_language_hint": ["Python", "Python", "Python", "Python", "Python"],
    }
)
builder.with_seed_dataset(dd.DataFrameSeedSource(df=seed_df))

# ---------------- Sampler columns: one per sampler type ----------------
S = dd.SamplerType
samplers = [
    ("record_id", S.UUID, dd.UUIDSamplerParams(prefix="rec-", short_form=True)),
    ("difficulty", S.CATEGORY, dd.CategorySamplerParams(values=["easy", "medium", "hard"], weights=[0.3, 0.5, 0.2])),
    (
        "domain",
        S.CATEGORY,
        dd.CategorySamplerParams(values=["backend", "data", "devops"]),
    ),
    (
        "sub_domain",
        S.SUBCATEGORY,
        dd.SubcategorySamplerParams(
            category="domain",
            values={
                "backend": ["APIs", "auth", "caching"],
                "data": ["ETL", "analytics", "validation"],
                "devops": ["CI/CD", "monitoring", "deployment"],
            },
        ),
    ),
    ("author", S.PERSON_FROM_FAKER, dd.PersonFromFakerSamplerParams(locale="en_US")),
    ("years_experience", S.UNIFORM, dd.UniformSamplerParams(low=1, high=15, decimal_places=1)),
    ("estimated_minutes", S.GAUSSIAN, dd.GaussianSamplerParams(mean=30, stddev=8, decimal_places=0)),
    ("bug_reports", S.POISSON, dd.PoissonSamplerParams(mean=2)),
    ("tests_passed", S.BINOMIAL, dd.BinomialSamplerParams(n=10, p=0.8)),
    ("is_production", S.BERNOULLI, dd.BernoulliSamplerParams(p=0.4)),
    ("latency_ms", S.BERNOULLI_MIXTURE, dd.BernoulliMixtureSamplerParams(p=0.7, dist_name="expon", dist_params={"scale": 120})),
    ("lines_changed", S.SCIPY, dd.ScipySamplerParams(dist_name="lognorm", dist_params={"s": 0.6, "scale": 80}, decimal_places=0)),
    ("created_at", S.DATETIME, dd.DatetimeSamplerParams(start="2026-01-01", end="2026-12-01", unit="D")),
    ("review_delay", S.TIMEDELTA, dd.TimeDeltaSamplerParams(dt_min=1, dt_max=10, reference_column_name="created_at", unit="D")),
]
for name, stype, params in samplers:
    builder.add_column(dd.SamplerColumnConfig(name=name, sampler_type=stype, params=params))

# ---------------- Expression column ----------------
builder.add_column(
    dd.ExpressionColumnConfig(
        name="author_name",
        expr="{{ author.first_name }} {{ author.last_name }}",
    )
)

# ---------------- LLM text (with reasoning + full trace) ----------------
builder.add_column(
    dd.LLMTextColumnConfig(
        name="task_description",
        model_alias="llm",
        prompt=(
            "Write a concise ({{ difficulty }}) programming task, 2-3 sentences, about '{{ seed_topic }}' "
            "in the {{ domain }}/{{ sub_domain }} area. Only output the task text."
        ),
        with_trace=dd.TraceType.ALL_MESSAGES,
        extract_reasoning_content=True,
    )
)

# ---------------- LLM code ----------------
builder.add_column(
    dd.LLMCodeColumnConfig(
        name="solution_code",
        model_alias="llm",
        code_lang=dd.CodeLang.PYTHON,
        prompt="Write a short, self-contained {{ seed_language_hint }} solution for this task:\n{{ task_description }}",
    )
)


# ---------------- LLM structured ----------------
class TaskMetadata(BaseModel):
    title: str = Field(description="Short title for the task")
    tags: list[str] = Field(description="3-5 keyword tags")
    complexity: Literal["O(1)", "O(log n)", "O(n)", "O(n log n)", "O(n^2)", "other"]
    summary: str = Field(description="One-sentence summary of the solution")


builder.add_column(
    dd.LLMStructuredColumnConfig(
        name="task_metadata",
        model_alias="llm",
        output_format=TaskMetadata,
        prompt="Describe this task and solution.\nTask: {{ task_description }}\nCode:\n{{ solution_code }}",
    )
)

# ---------------- LLM judge ----------------
builder.add_column(
    dd.LLMJudgeColumnConfig(
        name="quality_judgement",
        model_alias="llm",
        prompt="Evaluate the solution.\nTask: {{ task_description }}\nCode:\n{{ solution_code }}",
        scores=[
            dd.Score(
                name="correctness",
                description="Does the code correctly solve the task?",
                options={1: "Wrong", 2: "Partially correct", 3: "Mostly correct", 4: "Correct"},
            ),
            dd.Score(
                name="readability",
                description="Is the code clean and readable?",
                options={1: "Poor", 2: "Fair", 3: "Good", 4: "Excellent"},
            ),
        ],
    )
)

# ---------------- Validation: code linting ----------------
builder.add_column(
    dd.ValidationColumnConfig(
        name="code_lint",
        target_columns=["solution_code"],
        validator_type=dd.ValidatorType.CODE,
        validator_params=dd.CodeValidatorParams(code_lang=dd.CodeLang.PYTHON),
    )
)


# ---------------- Validation: local callable ----------------
def compiles(df: pd.DataFrame) -> pd.DataFrame:
    def _ok(src: str) -> bool:
        try:
            compile(src, "<generated>", "exec")
            return True
        except SyntaxError:
            return False

    return pd.DataFrame({"is_valid": df["solution_code"].map(_ok)})


builder.add_column(
    dd.ValidationColumnConfig(
        name="code_compiles",
        target_columns=["solution_code"],
        validator_type=dd.ValidatorType.LOCAL_CALLABLE,
        validator_params=dd.LocalCallableValidatorParams(validation_function=compiles),
    )
)


# ---------------- Custom column ----------------
@dd.custom_column_generator(required_columns=["solution_code", "tests_passed"])
def code_stats(row: dict) -> dict:
    code = row["solution_code"] or ""
    row["code_stats"] = {
        "num_lines": len(code.splitlines()),
        "num_functions": code.count("def "),
        "test_pass_rate": row["tests_passed"] / 10,
    }
    return row


builder.add_column(dd.CustomColumnConfig(name="code_stats", generator_function=code_stats))


if __name__ == "__main__":
    designer = DataDesigner(artifact_path=OUT_DIR / "artifacts", model_providers=[provider])
    results = designer.create(builder, num_records=NUM_RECORDS, dataset_name="llm_all_columns")
    df = results.load_dataset()

    out_json = OUT_DIR / "llm_sample_dataset.json"
    records = json.loads(df.to_json(orient="records", date_format="iso", default_handler=str))
    out_json.write_text(json.dumps(records, indent=2, ensure_ascii=False))
    results.export(OUT_DIR / "llm_sample_dataset.jsonl")
    (OUT_DIR / "config.json").write_text(json.dumps(builder.build().model_dump(mode="json", exclude={"seed_config"}), indent=2, default=str))
    print(f"Wrote {len(df)} records, {len(df.columns)} columns -> {out_json}")
    print(list(df.columns))
