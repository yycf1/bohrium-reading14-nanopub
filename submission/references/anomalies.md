# 六类异常的检测、处置与输出（题面点名清单）

每类异常都有确定性检测（ingest/commit 内置）与演示测试（`verification/test_anomalies.py`）。原则：**被检测到、有明确处置、在 result.json 留痕、不猜测补全**。

## 1. 扫描版无文本层
- **检测**：ingest 逐页统计原生字符数 ≈0 的页（`missing_text_layer` anomaly）；乱码字体页同法（garbled）。
- **处置**：已装 tesseract 则自动 OCR（段 `text_source: "ocr"`，相关断言 confidence 至多 medium，`note` 注明 OCR 来源）；未装则该页只留占位段 `[MISSING_TEXT_LAYER: page N]`，断言仅从有文本层的页生成。
- **输出**：`anomalies_and_issues[]` 记录页码与处置；`uncertainty` 列出受影响断言。

## 2. 原文无法访问
- **检测**：`--input`/`--case` 目录找不到文件、文件为空、PDF 打不开或加密。
- **处置**：ingest 退出码 1 并写 `manifest.json` 错误对象；result.json `status: "cannot_answer"`，`status_reason: "source_unavailable: ..."`。**不生成任何断言，不引用记忆中的论文内容**。
- **输出**：缺失项、已尝试的路径、影响范围（全部任务）。

## 3. 证据跨图表
- **检测**：一条记录的 evidence 引用 ≥2 个段，或段类型为表行/表题注/图题注（`evidence_kind_should_be_composite` 告警）。
- **处置**：设 `evidence_kind: "composite"`，各部分各自带定位（题注一条 quote、表行一条 quote）；由表值推导的结论（如"较基线提升 3.2"来自两行相减）设 `indirect` 并在 `confidence_basis` 写推导链。图片型表格（`IMGT` 段）无文本层：保留题注证据，数值部分标 `needs_vision`，**不猜单元格**。
- **输出**：composite 的各 quote 与定位分别可回查；图片依赖项进 `uncertainty`。

## 4. 断言找不到支撑片段
- **检测**：commit 引文逐字校验不命中（`evidence_not_found`），或起草时 `find` 检索为空。
- **处置**：两次定位尝试（目标段 + 全文检索）仍无支撑 → 该断言保留原文措辞，`status: "unsupported"`，commit 归入 `unresolved_claims`（含已搜索范围），**不删除、不硬凑引文、不改写断言去迎合可找到的句子**。
- **输出**：`unresolved_claims[]`：文本、原因、已搜索位置。

## 5. 断言与证据冲突
- **检测**：数值锚点缺失（断言数值不在引文中）；极性翻转（引文有否定而断言没有）；方向翻转（increase↔decrease/higher↔lower）；限定加强（may→prove）。
- **处置**：status 强制 `conflict`（`direction_conflict`/`polarity_conflict`）或 `needs_review`（`numeric_anchor_missing`/`certainty_overreach`）；断言与引文**都保留**在记录里供人工裁决；修复 = 改断言或换引文，二选一并保留修复记录于 `change_records`。
- **输出**：`issues_hard` 中的 check 名 + detail + fix；`limitations` 汇总未裁决冲突数。

## 6. 字段缺失
- **检测**：commit 逐记录查 G3 必填字段；ingest 逐元数据字段查找不到；result 合同字段查无 canonical 映射。
- **处置**：记录级字段缺失 → `field_missing` 硬伤，该记录 `needs_review`；元数据缺失 → 该字段 `null` + `notes` 说明（"not found in document; reported as null, not invented"）；合同字段无映射 → 置 null + `_contract_field_notes`，由 Agent 按 task.md 语义补齐后重跑 verify。
- **输出**：issues/notes 如上；绝不以占位文本或编造值充数。

## 稳定性（不同期刊、篇幅、含图表论文、重复运行）

- 切分、定位、校验全部脚本化：同一输入文件（按 doc_sha256 锁定）重复运行，段 ID、断言 hash、校验结果完全一致（`verification/test_anomalies.py::test_determinism` 演示）。
- 不同期刊版式：单栏/双栏/NeurIPS 网格作者块/Nature 图文混排首页均已实测（见 README 测量节）；版式解析失败时降级为行序输出并如实标注，不中断。
- 长文：batch 按 8 段/次分页服务（`--skip`），不因篇幅爆预算；结果先落盘骨架再增量完善。
