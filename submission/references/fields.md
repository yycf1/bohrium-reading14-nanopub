# 字段字典（nanopublication 记录规范）

每条断言记录（`nanopublications[]` 的一项 / `nanopubs.jsonl` 的一行）的字段定义。序列化：result.json 内嵌 + JSONL 一行一条 + Turtle（nanopubs.ttl）。

## 断言本体

| 字段 | 类型 | 说明 |
|---|---|---|
| `assertion_id` | str | `np-001` 起顺序编号（commit 分配） |
| `assertion_hash` | str | sha256(doc_sha256 + 规范化断言文本 + 主定位)[:16]，确定性：同输入重复运行得到相同 hash |
| `text` | str | 单条可独立判断真假的断言（英文论文用英文原文措辞），含必要限定 |
| `subject` | str | 主体（论文中真实出现的对象，词形尽量取自引文） |
| `predicate` | str | 受控谓词，见 `predicates.md`；方向恒为 subject → object |
| `object` | str | 客体（数值带单位，如 `28.4 BLEU`） |
| `claim_type` | enum | `method` / `result` / `background` / `limitation` / `dataset` |
| `conditions` | str[] | 适用条件与范围（数据集名、任务、设定），从原文抽出 |

## 证据与定位

| 字段 | 类型 | 说明 |
|---|---|---|
| `evidence[]` | list | ≥1 条；每条 `{quote, seg_id, char_span, page, bbox, section, kind, seg_kind, note}` |
| `evidence[].quote` | str | **逐字引文**，必须能在 `seg_id` 指向的段落里逐字符找到（脚本硬校验） |
| `evidence[].seg_id` | str | ingest 分配的段 ID（如 `P0015`、`TBLR0042`） |
| `evidence[].char_span` | [s,e] | 引文在**该段规范化文本**中的字符区间（commit 自动解析） |
| `evidence[].page` | int | PDF 页码，从 1 起（文本类输入为 null） |
| `evidence[].bbox` | [x0,y0,x1,y1] | 所在段的框（PDF 点，左上原点）；指段框而非精确引文框 |
| `evidence[].kind` | enum | `direct` / `table` / `caption` / `composite-part` |
| `evidence_kind` | enum | 整条：`direct`（引文直陈）/ `composite`（跨段、跨图表）/ `indirect`（由证据推导，需写依据） |

## 来源元数据（`source_metadata`，ingest 挖掘）

`title` / `authors[]` / `year` / `venue` / `doi` / `arxiv` / `version` —— 全部取自文档本身（题区块、版权行、arXiv 戳、PDF 元数据），每个字段附 `origin` 与 `notes`；**找不到的一律 `null` 并注明，不编造**。`doc_sha256` 锁定输入版本；`language` 为语种。

## 置信度与状态

| 字段 | 说明 |
|---|---|
| `confidence.level` | `high`（direct 且无警告）/ `medium`（有警告）/ `low`（有硬伤或无证据） |
| `confidence.basis` | 一句话依据，如 "verbatim quote verified at locator; single quantified fact" |
| `status` | `verified` / `needs_review` / `conflict`（与证据方向/数值冲突，留人工裁决）/ `unsupported`（无证据，进 `unresolved_claims`） |
| `issues_hard` / `issues_warn` | commit 判定结果，每条含 `check/detail/fix` |

## 顶层运行状态（result.json）

`case_id`、`status`（`completed`/`partial`/`cannot_answer`）、`status_reason`、`verification.checks`（分子/分母口径的核验统计）、`unresolved_claims[]`、`anomalies_and_issues[]`、`uncertainty[]`、`limitations[]`、`change_records[]`；`output_contract` 要求的字段自动映射（同义字段名共享同一内容），无法映射的留 null 并在 `_contract_field_notes` 说明。
