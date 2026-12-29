# quitpoint：让模拟玩家更像真人

研究问题：真人会在哪一步离开，为什么。UnknownPlayer 是产品主体，这里放原型和实验，验证有效的做法再搬进 `unknownplayer/`。

下一项设计评审见[有限视野与主动观察](limited-vision-review.md)。请按 D1 至 D5 分别确认默认设置、清晰范围、再看规则、回放证据和开放条件。

- `patches/dxts-game.patch`：给 [DXTS](https://github.com/portmantoad/dxts)（Apache-2.0，`d2e8b2e`）加的游戏支持：角色能看到按视线模糊的画面、等引导气泡出现再观察、奖励和进展恢复耐心、自动战斗可以一直看着、中文按词切分
- `trial/`：试跑用的玩家和目标
- `scripts/run-trial.sh`：跑一批；`scripts/claude-metered.mjs`：记录每次调用的花费，读 `runs/budget.json` 的上限；`scripts/dry.ts`：不调用模型的自查
- `setup.sh`：取回 DXTS 并打补丁

## 目前的结论

- 能找出卡点：试跑撞出过一个真问题（引导写着"点任意处继续"，点气泡没反应）。
- 新旧版成对比较做过一次，按事先定的标准是**不确定**（3 局里 2 局分得出）。
- **还不能预测玩家在哪离开**：耐心的加减分是假设值，没有真人数据校准。
