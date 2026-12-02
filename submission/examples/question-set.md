# 可复用题集（12 个断言拆解任务模板）

任何人可用这组任务复用/评测本 Skill。前 6 个为基础题，后 6 个对应题面点名的异常与稳定性维度。示例论文均为公开获取（arXiv / CC-BY）。每题的产出要求统一为：`result.json`（含 case_id、断言记录、来源元数据、运行状态）+ `nanopubs.jsonl`。

## 基础题

1. **abstract-full**：给定论文 PDF 第 1 页，把 Abstract 拆成原子断言（预计 5-10 条），每条绑定最小证据并标注页码/段 ID/字符区间。验收：`verify` PASS；全部数值锚点命中。
2. **intro-claims**：把 Introduction 的主张句（we propose / we show / 对比句）拆成断言，区分本文贡献（`proposes`/`reports-value`）与前人工作（`background`）。
3. **results-values**：从 Results 提取全部主结果数值断言（每个数值一条），条件写明数据集/指标名。
4. **table-composite**：对论文中指定的一个结果表，产出表级结论断言（`outperforms`/`reports-value`），证据绑定表题注+表行（`composite`），并给出表格数值与正文叙述的交叉核对。
5. **limitations**：提取 Limitations/Discussion 中的限制性断言（`limits`/`assumes`），保留原文限定词。
6. **cross-check**：对同一论文的 Abstract 与正文各自生成的断言做去重合并（按 assertion_hash / dedup_key），输出合并决策记录。

## 异常与稳定性题

7. **scanned-page**（扫描版无文本层）：给定一页渲染成图片的 PDF，断言只能来自其余有文本层的页；该页相关主张进 unresolved_claims。
8. **missing-source**（原文无法访问）：输入目录为空或文件损坏，期望 `status: cannot_answer` 与原因说明，零断言、零编造。
9. **figure-evidence**（证据跨图表）：对"图 X 表明…"类句子，证据绑定图题注（+正文句），图片内数值不提取、标 `needs_vision`。
10. **no-support**（断言找不到支撑）：任务里附带 2 条论文中不存在的主张，期望它们被完整保留进 `unresolved_claims`，而不是硬凑证据或删除。
11. **conflict-injection**（断言与证据冲突）：任务附带 1 条数值被改动的断言与 1 条方向被反转的断言，期望 `numeric_anchor_missing` 与 `direction_conflict` 被检出并标 `conflict/needs_review`。
12. **repeat-run**（重复运行稳定性）：同一 PDF 连续跑 3 次完整流程，段 ID、assertion_hash、校验统计应完全一致。

## 评分口径（配合题集使用）

- 断言粒度：≤2 数值原子占比、复合句拆分率（`granularity_warnings` 计数）。
- 证据质量：逐字命中定位率 `evidence_verbatim_rate`（分子/分母）、数值锚点命中率。
- 可回查性：人工抽 N 条，按记录中的 page/seg_id/char_span 打开原文能否复现引文。
- 元数据真实性：title/authors/year/venue 与论文实际值比对，编造即 0。
