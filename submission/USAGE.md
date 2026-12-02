# USAGE：独立使用本 Skill

一句话：把一篇论文的段落拆成一条条可独立判断真假的科研断言（nanopublication），每条绑定**逐字可回查**的最小证据与来源元数据，脚本硬校验后导出机器可读的三种格式。

## 1. 依赖与入口

- Python 3.9+。PDF 解析优先 `pymupdf`（`pip install pymupdf`），缺它自动降级 `pypdf`，再降级 `pdftotext`（Poppler）。OCR 可选：装 `tesseract` 才会用于无文本层页，不装则如实留缺口。
- 其余全部标准库。Windows/Linux 均可；`python` 不存在时用 `python3`。

```sh
S=<本目录>                      # 例如 E:\...\submission 或 /skills/weekly-skill
PY=python                       # 或 python3
"$PY" -B "$S/scripts/np_ingest.py" --input paper.pdf --out work/np --result-out out/result.json
"$PY" -B "$S/scripts/np_io.py" outline work/np
"$PY" -B "$S/scripts/np_io.py" batch work/np --section Abstract --max 8
# ……起草 work/np/draft.json（字段模板见下）……
"$PY" -B "$S/scripts/np_io.py" commit work/np --draft work/np/draft.json --out out/result.json
"$PY" -B "$S/scripts/np_io.py" verify work/np --result out/result.json   # exit 0 = PASS
```

无 `--input` 时从 `--case` 所在目录自动发现输入（支持 PDF/MD/TXT/JSON/DOCX）。

## 2. 输入输出

- **输入**：论文文件 + 可选 `case.json`（`case_id`、`output_contract`、`pages`）与 `task.md`。
- **draft.json**：JSON 数组，每项最小字段：
  ```json
  {"text": "断言（≤2 个数值原子，保留限定）", "subject": "主体", "predicate": "reports-value",
   "object": "28.4 BLEU", "claim_type": "result", "conditions": ["WMT 2014 En-De"],
   "evidence": [{"quote": "逐字引文", "seg_id": "P0015"}],
   "evidence_kind": "direct", "confidence_basis": "一句话依据"}
  ```
- **输出**：`result.json`（合同字段自动映射 + 运行状态 + 不确定性）、`nanopubs.jsonl`（一行一条，含定位与校验结果）、`nanopubs.ttl`（RDF Turtle）。字段含义见 `references/fields.md`。

## 3. 校验会拦住什么

commit/verify 对每条记录硬校验：引文逐字命中所声称的段落（错了告诉你实际在哪段）、断言中的每个数值必须出现在引文里（防幻觉数字）、粒度（>2 数值原子或复合句必拆）、极性与增减方向不得与引文冲突、may 不得加强为 prove、受控谓词（`references/predicates.md`）、近重复去重。判据全文见 `references/granularity.md`。修复循环：按 `hard_issues_by_record` 改 draft → 重跑 commit → verify PASS。

## 4. 异常与失败处理

六类（扫描版无文本层 / 原文无法访问 / 证据跨图表 / 断言找不到支撑 / 断言与证据冲突 / 字段缺失）的检测、处置与输出速查表见 `references/anomalies.md`。总原则：所有检测到的异常写入 `anomalies_and_issues` 与 `uncertainty`，找不到的字段为 `null`，**宁留缺口不编造**。

## 5. 自查与最小示例

- 最小输入/调用/示意输出：`examples/sample-nanopubs.jsonl`（20 条，标注 `example: true`，来自公开论文 arXiv:1706.03762；是示意输出，不是正式案例结果）+ 配套任务模板 `examples/question-set.md`。
- 自查清单：① verify exit 0；② `evidence_verbatim_rate` 分母覆盖全部记录；③ 抽 3 条按 page+seg_id+char_span 回原文复现引文；④ 元数据字段与论文首页人工比对；⑤ `unresolved_claims`/`conflict` 条目都有原因。

## 6. 适用范围、限制与维护

- 适用：英文/中文科研论文 PDF 与纯文本，arXiv、ACL、NeurIPS、Nature Communications 等版式实测可用；断言以英文原文措辞为主。
- 限制：图片型表格/公式不提取数值（保留锚点标 `needs_vision`）；无文本层且无 OCR 时该页留缺口；元数据挖掘依赖文档自带信息，找不到即为 null；谓词词表 18 个，跨领域新关系需按 `predicates.md` 规则 5 扩展。
- 维护：判据集中在 `scripts/np_check.py`（粒度/充分性/冲突/去重），词表在其 `PREDICATES`，词表与判据文档（`references/`）与脚本同步更新；输入版本由 `doc_sha256` 锁定，重复运行结果确定性一致。
