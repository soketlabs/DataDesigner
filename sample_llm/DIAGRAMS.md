# Data Designer — Workflow & Repo Structure

## 1. Workflow (what happens on `DataDesigner.create()`)

```mermaid
flowchart TD
    U["User code / YAML / JSON"] --> B["DataDesignerConfigBuilder<br/>(data-designer-config)"]
    S[("Seed data<br/>DataFrame / files / HF / agent rollouts")] --> B
    M["ModelProvider + ModelConfig<br/>(any OpenAI-compatible model, e.g. behind an SGLang router)"] --> B
    T["MCP tool configs"] --> B
    B --> C["DataDesignerConfig<br/>(pure data, pydantic)"]

    C --> COMP["compile_data_designer_config<br/>engine/compiler.py"]
    COMP --> V1{"Static validation<br/>Jinja refs, code cols, processors"}
    V1 -- error --> ERR["DataDesigner errors"]
    V1 -- ok --> TOPO["Topological sort of columns<br/>(dependency DAG)"]

    TOPO --> DB["DatasetBuilder<br/>engine/dataset_builders"]
    DB --> REG["ColumnGeneratorRegistry<br/>column type -> generator"]
    DB --> RG["Split rows into row groups"]
    RG --> SCH["AsyncTaskScheduler<br/>FairTaskQueue + TaskAdmissionController"]

    SCH --> G1["Sampler generators<br/>sampling_gen (no LLM)"]
    SCH --> G2["LLM text / code / structured / judge"]
    SCH --> G3["Expression (Jinja) / Custom (Python)"]
    SCH --> G4["Validators<br/>code lint, SQL, local callable, remote"]
    SCH --> G5["Embedding / Image"]

    G2 --> MF["ModelFacade<br/>retry · rate admission · usage tracking"]
    G5 --> MF
    G2 -. tool calls .-> MCP["MCPFacade<br/>MCP servers"]
    MF --> LLM[("LLM endpoints<br/>OpenAI-compatible")]
    G2 --> TR["Extra columns:<br/>{col}__trace, {col}__reasoning_content"]

    G1 & G2 & G3 & G4 & G5 & TR --> CK["Per-row-group checkpoint<br/>batch_*.parquet"]
    CK --> P["ProcessorRunner<br/>pre/post-batch, after-generation"]
    P --> PR["Profilers / analysis"]
    PR --> RES["DatasetCreationResults"]
    RES --> O1["load_dataset() -> pandas"]
    RES --> O2["export() -> JSONL / CSV / Parquet"]
    RES --> O3["push_to_hub() -> Hugging Face"]
```

## 2. Repo structure

```mermaid
graph LR
    ROOT["DataDesigner/"] --> PK["packages/"]
    ROOT --> DOCS["docs/<br/>notebooks, recipes"]
    ROOT --> ARCH["architecture/<br/>design docs"]
    ROOT --> SK["skills/<br/>agent skill for building datasets"]
    ROOT --> E2E["tests_e2e/"]
    ROOT --> PL["plans/ · fern/ · scripts/"]

    PK --> CFG["data-designer-config<br/>data_designer.config"]
    PK --> ENG["data-designer-engine<br/>data_designer.engine"]
    PK --> IFC["data-designer<br/>interface · cli · integrations"]
    PK --> SL["data-designer-slurm<br/>data_designer.slurm"]

    CFG --> CFG1["column_configs.py · sampler_params.py"]
    CFG --> CFG2["models.py · mcp.py · seed_source*.py"]
    CFG --> CFG3["config_builder.py · processors.py · validator_params.py"]
    CFG --> CFG4["plugins/ · lazy_heavy_imports.py"]

    ENG --> E1["compiler.py"]
    ENG --> E2["dataset_builders/<br/>async_scheduler, row_group_plan"]
    ENG --> E3["column_generators/<br/>registry + generators"]
    ENG --> E4["models/<br/>facade, clients, request_admission"]
    ENG --> E5["mcp/<br/>facade, registry"]
    ENG --> E6["sampling_gen/<br/>people, distributions, constraints"]
    ENG --> E7["validators/<br/>python, sql, local_callable, remote"]
    ENG --> E8["processing/ · analysis/ · storage/"]

    IFC --> I1["interface/<br/>DataDesigner, results"]
    IFC --> I2["cli/<br/>data-designer command"]
    IFC --> I3["integrations/<br/>OpenTelemetry"]

    SL --> S1["config/ · state/ · cli<br/>vLLM serving + job recovery"]

    SL -. imports .-> IFC
    IFC -. imports .-> ENG
    ENG -. imports .-> CFG
```

Import direction is strictly **slurm → interface → engine → config**.
