# 断言粒度判据与证据最小充分性判据

两类判据全部由 `np_check.py` 确定性执行（同名 check 名出现在 commit/verify 输出里），模型起草时按下表自查，脚本复核兜底。

## 一、粒度判据（拆得细）

| 判据 | check 名 | 级别 | 说明 |
|---|---|---|---|
| G1 单量化事实 | `granularity_two_numbers` / `granularity_must_split` | warn / **hard** | 一条断言 ≤2 个数值原子；>2 必拆。数据集年份（WMT **2014**、ImageNet **2012**）视为标识符不计入 |
| G2 非复合 | `possible_compound_claim` / `compound_claim` | warn / **hard** | 连接词分三档：①**新主语从句**（"achieves 28.4 BLEU **and** the baseline uses recurrence"——and/but/while/whereas 后跟短名词短语+动词）→ 必拆；②两个及以上从句级连接词（because/therefore/thus/however/";"）→ 必拆；③**同主语连续动词**（"computes …, divides …, **and** applies a softmax"）与单个从属连接词 → 告警，仅当各步可独立判断时才拆。名词并列（"between input **and** output"）不算复合。拆分时把连接词化为断言间关系（`causes`/`contrasts-with`），公共主语各自重写完整 |
| G3 三元组完整 | `field_missing` | **hard** | subject / predicate / object 之一为空即不合规 |
| G4 受控词表 | `predicate_off_vocab` | warn | 谓词不在 18 词表内；commit 给出映射建议 |
| G5 简洁 | `verbose_claim` | warn | >45 词：把适用范围移入 `conditions`，断言只留一个可判断命题 |

**粒度的操作定义**：一条断言可被单独证伪——找到它的反例不需要同时推翻另一条断言。"模型 A 在任务 T 上得分 S" 与 "模型 A 训练耗时 C" 是两条断言，即使出自同一句。

## 二、证据最小充分性判据（对得上 + 追得回）

| 判据 | check 名 | 级别 | 说明 |
|---|---|---|---|
| S1 逐字命中 | `evidence_not_found` / `evidence_wrong_segment` | **hard** | 每条 quote 必须能在声称的 seg_id 里逐字找到（容忍空白/连字/连音符差异）；错了会告诉你它实际在哪段 |
| S2 数值锚点 | `numeric_anchor_missing` | **hard**（indirect 降为 warn） | 断言中每个数值都必须出现在引文里——防"把 28.4 写成 30.1"式幻觉 |
| S3 主体锚定 | `anchor_missing` | warn | subject/object 的中心词应出现在引文中；改写过度会告警 |
| S4 最小性 | `evidence_not_minimal` | warn | 引文 ≤2 句、总计 ≤700 字符；若第一句已含全部锚点就不要带后续句 |
| S5 保真 | `hedge_lost` / `certainty_overreach` / `polarity_conflict` / `direction_conflict` | warn / **hard** | 限定词不丢（may/suggest/approx）；不加强为 proves/guarantees；否定极性与增减方向与引文一致，否则 status=`conflict` |
| S6 复合证据 | `evidence_kind_should_be_composite` / `table_is_image` | warn | 多段/跨图表证据必须标 `composite`；图片型表格标 `needs_vision`，不猜数值 |

**最小充分的操作定义**：删掉引文中任何一个句子后仍有断言的锚点缺失（数值、主体、方向词），则该引文是最小的；引文包含断言未提及的第二个独立结论时，则不充分对齐——缩小到只覆盖本断言的句子。

## 三、去重与合并（dedup）

dedup_key = `predicate + subject 中心词 + object 中心词 + 首个数值`。同 key 的记录被标 `near_duplicate`：合并（保留引文更完整的一条）或改写成可区分的两条（中心词不同）。重复运行同输入时 `assertion_hash` 相同，可直接按 hash 幂等合并。

## 四、置信度依据（写进 confidence.basis）

- `high`：direct 证据，逐字命中，单量化事实，无警告。
- `medium`：有警告（锚定/最小性/复合证据），或 composite。
- `low`：indirect 推导、OCR 来源、有未修复硬伤，或无证据（此时 status=unsupported）。
