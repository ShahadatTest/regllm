# Changelog

All notable changes to this project are recorded here.

## [Unreleased]

### Fixed

- Reject trailing newlines in provision jurisdiction and language codes, eCFR dates, and Singapore Statutes Online act codes.
- The TRL GRPO reward scores only the last assistant turn of a chat completion and gives an empty answer when there is none, matching `regllm eval` (#119).
- `regllm stats` counts a record whose `metadata.jurisdiction` is a list under each jurisdiction it names, and any other non-text value as `unknown`, instead of crashing (#121).
- Sentence splitting keeps citations containing `Pub. L.`, `Fed. Reg.`, `Ch.`, `Sch.` and `Regs.` together (#122).
- `regllm validate --provisions` rejects duplicate provision IDs and reports both positions (#120).
- A record whose `metadata.source_urls` is a single string is exported as a one-item list in `provenance.jsonl`, instead of being split into characters (#125).
- The placeholder check rejects a reference ending in a Unicode ellipsis "…" as well as "..." (#126).
- regllm build keeps at least one provision for training when --eval-fraction is high, and names the flag when its value is out of range (#24).
- Preference exports drop the punctuation after the old verdict when they reverse it, so a reference starting "No," or "Yes:" no longer gives a rejected answer such as "Yes. , the firm ..." (#106).
- A provision id, title or other required text field that YAML or JSON reads as a number, true/false or a date fails with a message that shows the value and says to put it in quotes (#103).
- `regllm validate --provisions` accepts a build output directory and distinguishes a missing provisions file from an empty one, naming the resolved file in errors (#109).
- Provision files with non-string `text`, `text_ref` or `retrieved_at` values report a schema error naming the source file instead of a traceback or silently coercing the value (#104).
- Records must give `schema_version` as the integer 1: `true`, `1.0` and `"1"` are rejected, and the error shows the value as written (#107).
- regllm build, export and fetch report an output path that is a file in one line instead of a traceback, before any work is done; other file errors, such as a missing permission, are one line too (#105).
- Sentence splitting no longer treats the end of words such as "parts." and "charts." as the abbreviation "arts.", so the next sentence is split off correctly (#102).
- examples/try/README.md gives the right number of eval records, and a test keeps it in step (#26).
- regllm export warns when the output folder still holds files from an earlier export, so a stale eval file is not uploaded by mistake (#18).
- Missing-field errors for provision files and records list the field names instead of a Python message (#22).
- Records files with the same record id twice are rejected instead of being exported twice or scored against the wrong record (#19).
- regllm eval scores only the last assistant turn when an answer is a list of chat messages, instead of the prompt and the answer together (#3).
- Records whose message content is not text, or whose citations are not a list, fail with a clear schema error instead of a traceback or a misleading message (#21).
- Compliance-check generation flips capitalised obligation words (Shall, MUST), so those sentences get a "No" item too (#7).
- Records whose metadata is not a JSON object are rejected by the schema instead of crashing stats and export (#5).
- regllm build rejects `--max-items` below 1 and an empty `--templates` list instead of silently dropping records or blaming the source text (#6).

### Added
- Tests for verdict parsing and citation scoring edge cases, including Markdown, word boundaries, partial citation recall and whitespace/case normalisation (#108).
- Installed packages can add sources through the `regllm.sources` entry-point group; `--help` lists them with their package name (#79).
- Tests for every id and answer key that regllm eval accepts; docs/integrations.md lists record_id too (#25).
- Four offline demo walkthroughs in `docs/demos`, with expected output; `scripts/demo.sh` runs demos 1 to 3 in CI and `tests/test_demos.py` covers demo 4.
- `lexcore` source: reads lexcore's pinned corpus from a local checkout into provisions, keeping lexcore's ids and refusing any row whose text does not match its lexcore sha256 pin (#31).
- Tests for the min_length check and the LLM grounding threshold (#12).
- Canonical schema (`regllm/schema.py`): `Provision` and `Record`, with
  citations and per-citation provenance hashes on every record, plus JSONL
  read and write helpers.
- Source-adapter protocol (`regllm/sources/base.py`) and `LocalTextAdapter`
  for markdown/text files with YAML front matter, JSON and JSONL.
- Deterministic, no-LLM template generation: requirement Q&A, definitions,
  yes/no compliance checks and comparisons, all built from the provision's own
  sentences.
- Optional LLM scenario enrichment through `litellm` (`llm` extra), off by
  default.
- Heuristic checks (schema, known citations, provenance, placeholders, length,
  grounding) that filter generated records.
- `regllm build`, `regllm validate` and `regllm stats` commands that exit
  non-zero on empty or fully rejected output.
- Example corpus of short US federal regulation provisions (public domain).
- CI with uv on Python 3.10 to 3.13: ruff, pytest and an end-to-end build.
- `regllm export RECORDS --to TARGET -o DIR [--split train|eval|all]` with
  targets for Azure AI Foundry (SFT, DPO, RFT with a `python` grader and a
  `score_model` rubric), AWS Bedrock (RFT with a reward Lambda and an optional
  RLAIF judge Lambda, Nova Converse SFT/DPO, prompt/completion SFT), Vertex AI
  Gemini (SFT, preference, RLFT reward function and Cloud Run service), TRL
  (SFT, DPO, GRPO `reward.py`), Together AI, Nebius Token Factory,
  Axolotl/Unsloth, Snowflake Cortex and an MLflow scorer. Each export writes a
  `README.md` with the upload and training steps and a `provenance.jsonl`
  sidecar. Eval records never go into train files.
- Generated graders embed a copy of the scoring core built from
  `regllm.graders` at export time; parity tests check each against `grade`.
- Deterministic DPO pairs from Yes/No compliance checks (the rejected answer
  is the reference with its verdict reversed).
- `regllm eval PREDICTIONS --records RECORDS` scores a model's answers per task.
- `docs/integrations.md`: per-service status, commands and grader contracts,
  including services whose vendors have retired fine-tuning.
- Source adapters for four jurisdictions, documented in `docs/sources.md`:
  `ecfr` (US eCFR API, gzip-aware, point-in-time dates), `eurlex` (EU acts by
  CELEX via CELLAR, split into articles and paragraphs, with DORA, MiFID II,
  MiFIR and AI Act shortcuts), `uk-legislation` (legislation.gov.uk
  `data.xml`, 5 second crawl delay), `sg-statutes` (Singapore Statutes Online,
  fetched only between 03:00 and 07:00 Singapore Time, or a saved copy), and
  `fca` and `mas`, which read user-supplied files only and never use the
  network. Each provision carries the source's attribution string.
- A standard-library HTTP client with an injectable fetcher, request spacing,
  backoff on 429/503 honouring `Retry-After`, and gzip decoding.
- `regllm fetch --source NAME ...` and the same source flags on
  `regllm build`; FCA and MAS output prints a redistribution warning.
- Offline test fixtures for eCFR, CELLAR, legislation.gov.uk and SSO; the test
  suite blocks network access.
- A redistribution `position` on every provision (`ships`, `fetch-for-user`,
  `user-files`, as in `docs/legal-positions.md`), set by each adapter and
  carried to records as `metadata.position`. `regllm stats` counts records by
  position, and `regllm build` / `regllm export` warn once when any record is
  not `ships`.
- Network sources honour `HTTPS_PROXY` / `HTTP_PROXY` / `NO_PROXY` and
  `SSL_CERT_FILE` / `SSL_CERT_DIR` (or `REQUESTS_CA_BUNDLE`).
- `--offline` (or `REGLLM_OFFLINE=1`) refuses all network access; `--path`
  reads saved eCFR XML, CELLAR XHTML and legislation.gov.uk `data.xml` files so
  air-gapped installations can run every source from local files.

- Source adapters for India, Brazil, Japan, the UAE and Saudi Arabia, with
  the positions in `docs/legal-positions.md`: `india-code` (fetch-for-user,
  DSpace discovery API, one request every 2 seconds); `sebi`, `rbi`, `ifsca`
  (your files only); `br-planalto` and `br-bcb` (ships; Planalto pages and the
  Banco Central `exibenormativo` JSON API, one provision per artigo with its
  §, incisos and alíneas, struck-out wording and editorial notes removed);
  `br-cvm` (ships, from your text files); `jp-egov` (ships; e-Gov law API v2,
  one provision per 条 with its 項, cited like 金融商品取引法第二十四条);
  `jp-fsa` (ships, your files) and `jp-jlt` (your files, labelled unofficial
  translation); `uae-federal` and `ksa-boe` (your files, with
  `--law-text-ships` to mark the law's own words `ships` and strip portal
  headings and notes); `cbuae`, `dfsa`, `difc`, `adgm`, `sama` (your files
  only); `uae-cma`, `vara` and `ksa-cma` (fetch-for-user HTML pages, host and
  robots.txt checks, PDFs refused with conversion instructions).
- Optional `language` (ISO 639-1) and `translation` fields on provisions,
  validated by the schema and carried into record metadata. Arabic is
  recorded as authoritative for UAE and Saudi sources and English versions as
  translations; English is authoritative for the DIFC, ADGM and DFSA.
- `--language` and `--law-text-ships` options on `regllm fetch` and
  `regllm build`.
- `docs/sources.md`: sections for each new jurisdiction, PDF conversion, a
  "Languages" section and a "Middle East" section with guidance for Gulf
  firms.

- NeMo Gym: the `regllm` resources server and environment are Supported.
  They were run inside Gym at `227e117`: `gym env validate`, `gym env test`,
  HTTP `/verify` calls and a `gym eval run` with an offline stub policy, with
  every reward equal to `grade`. `integrations/nemo-gym/gym/` now mirrors the
  Gym tree (`resources_servers/regllm`, `environments/regllm`), with a
  manifest, a row schema, verifier fixture cases and the server's tests.
  `install.py` replaces `make_data.py`: it copies the tree into a Gym checkout
  and writes the rows and the embedded scoring core. Its `--nvidia-header`
  option prepares the upstream contribution. Rows now carry `task_type`,
  `reference`, `citations` and `citation_hashes` as top-level fields instead
  of a nested `regllm_record`.

### Changed

- Text is normalised to Unicode NFC when read, and provenance hashes ignore
  the normalisation form.
- Sentence splitting handles Arabic (؟) and Japanese (。) punctuation and
  sentences that start with a non-ASCII capital or an uncased letter.
  `word_tokens` tokenises any script (each kana or kanji is a token), and the
  grounding score counts Japanese tokens.
- The definition and obligation patterns are English only: for provisions
  whose `language` is not English the definition and compliance-check
  templates are skipped instead of producing junk.
- The example corpus is now text fetched from the eCFR API with its
  attribution and retrieval date (same sections and citations).
- Definition detection recognises terms in typographic quotes (“term”,
  ‘term’), as written in eCFR and EUR-Lex text.
- `regllm/environments.py`: shared helpers for RL environments (split loading,
  rows that carry citations and the full record, reply extraction, reward
  metrics from `grade`).
- Community RL environment integrations under `integrations/`, each
  installable from a GitHub subdirectory and rewarded by `regllm.graders.grade`:
  a verifiers environment (`regllm-env`); Tinker SFT and rubric-RL data, a
  native cookbook `Env` and an RL training entry point; a NeMo Gym
  `verifiers_agent` config and a resources-server draft that embeds the
  generated scoring core; an AWS Nova Forge custom-environment bundler; an
  OpenPipe ART rollout; and an Eval Protocol evaluator.
- `tests/test_environments_smoke.py`: credential-free smoke tests that score
  the example corpus with fake policies through every integration.
- `docs/environments.md`: per-platform commands, status and the upstream code
  each integration was tested against.
- CI runs the integrations' pure-Python tests.

### Removed

- Web dashboard, REST API, Hugging Face hub sync and registry export,
  knowledge-base search (FAISS, BM25, graph), duplicate and placeholder
  modules, the FCA PDF downloader and the old documentation trees.

### Fixed

- Local sources skip files inside hidden folders (such as
  `.ipynb_checkpoints`) and README files in any letter case (#9).
