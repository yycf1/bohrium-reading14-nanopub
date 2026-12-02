---
name: nanopub-extract
description: Atomic scientific-claim (nanopublication) extraction with script-enforced evidence binding. Splits paper paragraphs into single, independently judgeable research assertions, binds each assertion to a minimal verbatim evidence quote with a page/segment/char-span locator that is verified verbatim by script, mines true source metadata (title/authors/year/venue/DOI/arXiv, honest nulls when absent), and hard-checks granularity, numeric-anchor sufficiency, polarity/direction fidelity and near-duplicates before exporting machine-readable result.json + nanopubs.jsonl + Turtle. Use when a task asks to 把论文段落拆成可独立判断真假的断言 / nanopublication 生成 / 断言拆解 / 证据绑定 / 断言校验 / 来源元数据 / claim extraction / bind evidence quotes / verify claims against a paper / produce structured claim records with locators.
---

# 科研断言拆解与证据硬绑定（Nanopublication）

突破方向：**证据绑定**——每条断言绑定"最小充分、逐字可回查"的证据片段，并给出可由脚本复核的原文定位（页码、段 ID、字符区间）。断言拆解粒度判据、受控谓词词表、去重合并规则由同一套脚本判据保证，完整规则见 `references/`。

## 1. 先读合同，立刻落盘骨架

读 `/input/case.json`（`case_id`、`output_contract`、材料）与 `/input/task.md`（任务动词、范围、点名的章节/材料）。本 Skill 安装在 `/skills/weekly-skill`（本地运行把 `S` 换成实际目录）；中间文件写 `/app/work/np`，最终产物写 `/app/output/`。

```sh
S=/skills/weekly-skill
PY=""; for p in python python3; do "$p" -c "import pymupdf" 2>/dev/null && PY="$p" && break; done
PY=${PY:-$(command -v python3 || command -v python)}
W=/app/work/np
"$PY" -B "$S/scripts/np_ingest.py" --case /input/case.json --out "$W" --result-out /app/output/result.json
```

一条命令完成：输入发现（PDF/MD/TXT/JSON/DOCX，PDF 按 `pymupdf -> pypdf -> pdftotext` 降级）→ 段落切分（跨栏/跨页接续、页眉页脚去噪）→ **来源元数据挖掘**（title/authors/year/venue/DOI/arXiv；找不到的字段如实为 `null` 并注明，绝不编造）→ 候选断言段打分 → 异常检测 → **写出符合合同的骨架 `result.json`**（含全部必填字段与 `case_id`）。

- 输出为 `status: error`（`source_unavailable`：原文无法访问/文件损坏）时：不编造断言，把 result.json 的 `status_reason`、`anomalies_and_issues` 写清楚即为一诚实结果。
- `task.md` 指定页码时补 `--pages 1-3`；正式案例的字段以 `case.json` 的 `output_contract` 为准，ingest 摘要会列出它们。

## 2. 选段、起草断言（模型只做判断）

```sh
"$PY" -B "$S/scripts/np_io.py" outline "$W"                       # 章节地图
"$PY" -B "$S/scripts/np_io.py" batch "$W" --section Abstract --max 8
"$PY" -B "$S/scripts/np_io.py" seg "$W" P0031                     # 段全文（含编号句子）
"$PY" -B "$S/scripts/np_io.py" find "$W" "half a quote..."        # 引文定位自检
```

`batch` 输出紧凑起草包（段 ID｜页码｜编号句子 S0..Sn｜数值/限定/交叉引用标记），**引文必须从 S 行原样复制**。按下列判据起草（`references/granularity.md` 为完整判据，`commit` 会逐条硬校验）：

1. **拆得细**：一条断言 ≤ 2 个数值原子，>2 必拆；并列/因果复合句必拆，公共上下文写进 `conditions`。
2. **主体与关系**：`predicate` 用受控词表（`references/predicates.md`，18 个），方向 subject→object 与原文一致；`claim_type` ∈ method/result/background/limitation/dataset。
3. **忠实原文**：may/suggest/approximately/in vitro 等限定不能丢，也不能把 suggest 加强成 prove；否定极性必须保留。
4. **最小充分证据**：包含断言中全部数值与主体/对象关键词的最短原句。证据跨图表（题注+表行、图+正文）用多条 quote 并设 `evidence_kind: composite`；由表格/图形推导出的结论设 `evidence_kind: indirect` 并在 `confidence_basis` 写明推导依据。图片型表格没有文本层，**不要猜单元格数值**。
5. **找不到支撑**：不要删掉也不要硬凑，保留该记录并写 `"status": "unsupported"`，commit 会把它归入 `unresolved_claims`。

草稿写为 JSON 数组 `/app/work/np/draft.json`（commit 会自动补齐其余字段）：

```json
[{"text": "The model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task.",
  "subject": "Transformer big model", "predicate": "reports-value", "object": "28.4 BLEU",
  "claim_type": "result", "conditions": ["WMT 2014 English-to-German"],
  "evidence": [{"quote": "Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, improving over the existing best results, including ensembles, by over 2 BLEU.", "seg_id": "P0015"}],
  "evidence_kind": "direct", "confidence_basis": "verbatim, single quantified fact"}]
```

## 3. 提交、修复循环、终验

```sh
"$PY" -B "$S/scripts/np_io.py" commit "$W" --draft "$W/draft.json" --case /input/case.json --out /app/output/result.json
"$PY" -B "$S/scripts/np_io.py" verify "$W" --case /input/case.json --result /app/output/result.json
```

`commit` 对每条记录执行确定性判定：**引文逐字命中定位**（不命中会告诉你引文实际在哪一段）、**数值锚点充分性**（断言中每个数值都必须出现在引文里，防编造数字）、**粒度判据**、**极性/方向/限定保真**（把 increase 写成 decrease、把 may 写成 prove 会被判 `conflict`）、**受控词表与近重复去重**；随后分配确定性 `assertion_id/assertion_hash`（同输入重复运行得到相同 ID），导出 `result.json`（自动映射 `output_contract` 字段）、`nanopubs.jsonl`（下游一行一条直接解析）与 `nanopubs.ttl`（RDF Turtle 序列化）。

- 输出里的 `hard_issues_by_record` 给出每条的修复指令：改 `draft.json` 里对应记录，重跑 `commit`，直到 `verify` 返回 PASS（exit 0）。
- `verify` 报 `contract_issues`（合同字段无 canonical 映射）时，按 `task.md` 语义把该字段手工补进 result.json，其余字段不动。
- 无法修好的记录（如证据跨图表且数值在图片里）保留并让 status 停在 `needs_review`/`conflict`，在 `limitations` 里说明——**宁留缺口，不写成事实**。

## 4. 六类异常处置（题面点名，各有演示测试）

| 异常 | 检测 | 处置与输出 |
|---|---|---|
| 扫描版无文本层 | ingest 逐页原生字符数≈0 | 装 tesseract 则 OCR（`text_source: ocr`，断言降置信）；否则该页留缺口，断言只来自有文本层的页；`[MISSING_TEXT_LAYER: page N]` |
| 原文无法访问 | 文件缺失/打不开/为空 | result.json `status: cannot_answer`，写明缺失项与影响范围；不产断言 |
| 证据跨图表 | 多条 quote 或表/图段 | `evidence_kind: composite`，各部分各自定位；图片内数值不猜，标 `needs_vision` |
| 断言找不到支撑 | commit 引文不命中 | 记录进 `unresolved_claims` 并给已搜索位置；不填空式补全 |
| 断言与证据冲突 | 数值不在引文 / 方向、极性翻转 | status 强制 `conflict`，断言与引文都保留，写人工裁决入口 |
| 字段缺失 | commit 逐字段检查 | 缺失字段标 `field_missing` 进 issues；元数据找不到如实 `null`+notes，不补造 |

完整字段字典见 `references/fields.md`，20 条真实示例断言见 `examples/sample-nanopubs.jsonl`（标注 `example: true`），可复用题集见 `examples/question-set.md`。

## 5. 预算与自查

预算 64 次请求 / 900 秒 / 单次 16,384 tokens：标准任务 ingest(1) + outline/batch(2-3) + 起草写盘(1) + commit(1) + 修复(1-2) + verify(1)，共 6-9 次工具调用。先保证 result.json 结构完整、状态诚实，再逐步完善断言数量；时间紧时优先覆盖 task.md 点名的章节。每次 `batch`/`seg` 输出都在几 KB 以内，不要直接读 `segments.json`（几百 KB，会撑爆上下文）。
