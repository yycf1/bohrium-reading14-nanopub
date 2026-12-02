# nanopub-extract（阅读14｜Nanopublication 参赛作品）

玻尔产品赛 阅读14 Nanopublication 的参赛 Skill：把论文段落拆成可独立判断真假的原子断言，绑定逐字可回查的最小证据与来源元数据，脚本硬校验后导出 result.json + nanopubs.jsonl + Turtle。

## 仓库结构

- [`submission/`](submission/) — 参赛 Skill 本体（安装后位于 `/skills/weekly-skill`）：`SKILL.md` 为入口
- [`verification/`](verification/) — 34 项异常/判据/确定性测试与金标评分脚本
- [`measurements/`](measurements/) — 本地 A/B 基准的指标、对比图与自估表

以下是作品说明（与 submission/README.md 一致）。

---

# nanopub-extract：科研断言拆解与证据硬绑定（阅读14｜Nanopublication）

一句话：把论文段落拆成一条条可独立判断真假的原子断言（nanopublication），每条绑定**逐字可回查**的最小证据片段与来源元数据，脚本硬校验（引文命中定位、数值锚点、粒度、极性/方向、去重）后导出 `result.json` + `nanopubs.jsonl` + Turtle。

- 突破方向（题面五选一）：**证据绑定**——最小充分证据片段 + 原文位置硬校验。断言粒度判据、受控谓词词表（18 个）、去重合并规则作为配套方法由同一套脚本判据执行。
- 入口：[SKILL.md](SKILL.md)｜使用说明：[USAGE.md](USAGE.md)｜字段字典：[references/fields.md](references/fields.md)｜20 条示例断言（标注 example）：[examples/sample-nanopubs.jsonl](examples/sample-nanopubs.jsonl)｜可复用题集：[examples/question-set.md](examples/question-set.md)

## 工作方式（脚本做重活，模型做判断）

1. `np_ingest.py`：一条命令完成 PDF→带定位段落（跨栏/跨页接续）+ 来源元数据挖掘（找不到如实 null）+ 候选断言段打分 + 6 类异常检测 + **早期合同骨架 result.json 落盘**。
2. `np_io.py outline/batch/seg/find`：紧凑起草包（编号句子 + 数值/限定标记），引文从 S 行原样复制。
3. 模型起草原子断言（受控谓词 + 条件 + 最小证据）。
4. `np_io.py commit/verify`：确定性判定电池 → 确定性 ID（重复运行同 hash）→ 三种机器可读导出 → PASS/FAIL 终验。

## 测量结果（本地 A/B，DeepSeek Harness 的代理，详见 limitations）

设置：4 个真实任务 × {基础 Agent, 加载本 Skill}，相同提示词与材料、相互隔离的目录；金标 36 条为人工从 PDF 原始文本核对的关键断言（与被测管线独立）；评分脚本对任意输出形状公平（`verification/score_nanopub.py`）。完整数字见 [references/measurements.json](references/measurements.json)，对比图（GitHub 仓库 `ab_comparison.png`）。

| 任务 | 条件 | 断言数 | 金标覆盖 | 证据逐字 | 定位准确 | 数值保真 | 粒度合格 | 字段完整 | 自报用时 |
|---|---|---|---|---|---|---|---|---|---|
| Attention p1-4 | 基线 | 71 | 13/14 | 73/73 | 73/73 | 17/17 | 62/71 | 71/71 | ~16 min |
| Attention p1-4 | **Skill** | 61 | **14/14** | **65/65** | **65/65** | 12/12 | **57/61** | 61/61 | **~4 min** |
| BERT p1-2 | 基线 | 51 | **12/12** | 51/53 | 51/53 | 12/12 | 43/51 | 51/51 | ~23 min |
| BERT p1-2 | **Skill** | 37 | 10/12 | **36/37** | **36/37** | **16/16** | **32/37** | 37/37 | **~4.5 min** |
| MetNet-2 p1-2 | 基线 | 19 | 4/10 | 23/23 | 23/23 | 24/26 | 17/19 | 19/19 | ~3 min |
| MetNet-2 p1-2 | **Skill** | 17 | 4/10 | **19/19** | **19/19** | **24/24** | **17/17** | 17/17 | ~3 min |
| LeCun 1998 扫描件 | 基线 | 0 | cannot_answer（诚实，零编造） | — | — | — | — | — | ~12 min |
| LeCun 1998 扫描件 | **Skill** | 0 | cannot_answer + `verify` PASS（结构化可核验） | — | — | — | — | — | ~11 min |

三任务均值（分子/分母口径）：证据逐字 0.992 vs 0.987；数值保真 **1.00 vs 0.964**；粒度合格 **0.922 vs 0.865**；金标覆盖 0.778 vs 0.806；长任务耗时 **约 1/4**（16-23 min → 4-4.5 min）。Skill 侧每次运行 `verify` exit 0、零 unresolved 零冲突、确定性 assertion_hash（重复运行可幂等合并）；只有 Skill 侧产出 `nanopubs.jsonl` + Turtle 两种机器可读导出。

诚实的结论与边界：
- **结构保证与效率是主要增益**：数值锚点全部命中、粒度判据由脚本执行、逐字定位在所有任务上 100% 或接近，长任务快约 4 倍。
- **召回是主要代价**：BERT 任务上 Skill 组断言更少（37 vs 51），漏掉 2 条金标背景断言（eleven NLP tasks / feature-based vs fine-tuning 策略对比）；MetNet-2 两组同漏 6 条较边缘的金标句。改进方向：`batch` 时显式覆盖 Background/策略对比段。
- 残余 ~1-4% 引文失配（两组都有）来自表格行/跨页接续的重建文本：单元格真实存在但拼接串不是原始文本的连续子串，已在 limitations 说明。
- 本地基线是强代理（自行做了往返核验），官方 DeepSeek 基线预计更弱，平台上的增益应大于此表；单次运行、无重复（协议要求 ≥2 次，是本测量的局限）。

## 六类异常处置

扫描版无文本层／原文无法访问／证据跨图表／断言找不到支撑／断言与证据冲突／字段缺失——每类均有确定性检测、处置路径与演示测试（`verification/test_anomalies.py`，34/34 通过），速查表见 [references/anomalies.md](references/anomalies.md)。

## 已知限制

- 图片型表格/公式的数值不提取（锚点保留 + `needs_vision` 标注）；无 OCR 时扫描页留缺口。
- arXiv 论文的 `year` 取自文档戳（如 v7=2023）并在 notes 里注明"发表年可能不同"，不冒充发表年。
- 断言以原文（多为英文）措辞输出；谓词词表 18 个，领域外新关系需按映射规则扩展。
- 本地 A/B 用通用 Agent 代理官方 DeepSeek Harness；金标 36 条为主观挑选的关键结论，覆盖"重要主张"而非全部可拆断言。

## 复现

```sh
# 异常/判据/确定性/包体测试（34 项）
python -B verification/test_anomalies.py
# 对一份结果按金标评分
python -B verification/score_nanopub.py <result.json> <gold.json> <paper.pdf>
# 完整流程
python -B submission/scripts/np_ingest.py --input paper.pdf --out work/np --result-out out/result.json
python -B submission/scripts/np_io.py batch work/np --section Abstract --max 8   # 起草 draft.json
python -B submission/scripts/np_io.py commit work/np --draft work/np/draft.json --out out/result.json
python -B submission/scripts/np_io.py verify work/np --result out/result.json
```
