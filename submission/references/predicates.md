# 受控谓词词表与映射规则

方向恒为 **subject → object**。断言的谓词必须取自下表；`commit` 对词表外的谓词给出告警和映射建议（`np_check.py:PREDICATES.map_from` 为脚本内置的同一份映射）。

| 谓词 | 含义（A=subject, B=object） | 表层动词映射示例 |
|---|---|---|
| `reports-value` | A 取得数值 B（指标/度量） | reports, achieves, reaches, obtains, yields, scores, is |
| `proposes` | （作者）提出方法 A | propose, present, introduce, develop |
| `uses-method` | A 使用方法/组件 B | uses, employs, applies, adopts, based on, incorporates |
| `outperforms` | A 优于基线 B | outperforms, surpasses, beats, exceeds, better than, superior to |
| `improves` | A 相对 B 提升（或提升量 B） | improves, enhances, boosts, increases, gains |
| `reduces` | A 降低 B | reduces, decreases, lowers, drops, diminishes |
| `causes` | A 导致 B | causes, leads to, results in, drives, induces, triggers |
| `correlates-with` | A 与 B 相关 | correlates, associates with, linked to |
| `has-property` | A 具有性质 B | has, exhibits, shows, possesses, is characterized by |
| `evaluated-on` | A 在数据集/基准 B 上评测 | evaluated on, tested on, benchmarked on |
| `uses-dataset` | A 使用数据集 B | trained on, uses dataset, built from |
| `consists-of` | A 由部件 B 组成 | consists of, comprises, contains, includes |
| `requires` | A 需要/依赖 B | requires, needs, depends on |
| `limits` | A 受限于 B（局限性） | limits, is limited by, constrained to, fails to, does not apply to |
| `assumes` | A 假设 B | assumes, presupposes, hypothesizes |
| `contrasts-with` | A 与 B 相反/不同 | contrasts with, unlike, differs from, whereas |
| `extends` | A 扩展先前工作 B | extends, builds on, generalizes |
| `applies-to` | A 适用于场景 B | applies to, valid for, suitable for |

## 映射与方向规则

1. **被动语态转主动方向**："X is outperformed by Y" → subject=Y, predicate=`outperforms`, object=X。
2. **比较句**："A achieves higher F1 than B (by 3.2)" → 一条 `outperforms`（object=B），提升量 3.2 若要保留，另起一条 `reports-value`（object=`F1 improvement of 3.2 over B`），共享同一证据或各自绑定。
3. **方法句**："We propose X, which uses Y" → 拆两条：`proposes`(object=X) 与 `uses-method`(subject=X, object=Y)。
4. **图表句**："Table 2 shows A achieves 94.9" → predicate=`reports-value`，证据绑定表题注与表行（`composite`），交叉引用 `Table 2` 记入引文。
5. 谓词选择歧义时优先选更具体的（`outperforms` 优于 `has-property`），并在 `notes` 写明原文动词。
6. 中文论文：谓词仍用本词表（英文），subject/object 保留中文原词；claim_type 与条件同样保留原文措辞。
