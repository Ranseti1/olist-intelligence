# Olist Intelligence

**电商履约与客户体验决策平台** · DecisionFlow 独立版

如果客服每天只能回访 100 笔订单，哪些订单值得优先联系？如果商家治理团队只能调查 20 家店铺，增加人力能覆盖多少额外问题？本项目用 Olist 巴西电商公开数据回放这两类经营决策，从订单清洗、时点验证到名单导出和经营汇报。

一条完整操作流程：**设置业务日期和资源容量 → 比较策略 → 查看入选原因与覆盖限制 → 导出名单 → 保存方案 → 生成汇报**。

[管理层摘要](assets/report_samples/olist_executive_summary.pdf) · [经营诊断](assets/report_samples/olist_business_diagnostics.pdf) · [商家治理](assets/report_samples/olist_seller_governance.pdf) · [策略比较](assets/report_samples/olist_strategy_comparison.pdf) · [口径与方法说明](docs/methodology.md) · [English](README.en.md)

![Olist 独立版经营工作台](assets/standalone-workbench.png)

> 上图为当前独立版经营工作台（构建版预览截图），直接进入 Olist 工作台，报告中心与数据管理已开放。

![商家调查策略与三个时间验证窗口](assets/seller-strategy.png)

> 策略实验室中的商家调查覆盖曲线与三个时间验证窗口对照。

## 从差评诊断到资源分配

| 业务问题 | 历史回放发现 | 如何使用 |
| --- | --- | --- |
| 只关注延迟订单够吗？ | 延迟且有评分的订单中 62.40% 给出差评，但全部差评中 67.55% 来自未延迟订单 | 结合商品反馈和履约环节排查 |
| 每天回访 100 单，怎样分配？ | 在有可观测结果的入选订单中，模型排序的差评命中率为 14.13%，随机基准约 9.76% | 查看签收日结束时仍未评价的订单，导出名单 |
| 商家调查应当扩容吗？ | 20 家商家覆盖历史正向超额差评的 61.88%。在首个未来验证窗口 W1，调查 20 家后全体未来覆盖率已达 88.97%，扩至 30 家未再提升 | 在三个滚动窗口中对照历史集中度与未来覆盖，扩容前先看边际效果 |
| 候选池是否限制了效果？ | W3 候选池覆盖上限仅 38.67%，池内未来覆盖 82.20% 但全体未来覆盖仅 31.79% | 先检查候选池更新机制，再决定是否增加调查容量 |

### 分析边界

- 九张表包含 99,441 笔订单。96,470 笔有效送达订单中有 95,824 笔评分，1–2 星为差评，共 12,270 笔。未评价不计为好评。
- 客服名单按当时可见信息分流。V1.2 使用严格时间划分和 14 天观察窗，已评价订单不参与主动回访预测。模型分数用于排序，不直接代表可挽回的差评数。
- 商家基准在品类和卖家州内剔除本店，样本不足时逐级回退。超额差评用于安排调查，不能直接认定商家责任。三个滚动窗口存在重叠。
- 配送承诺调整只重算历史订单分类。所有结果来自历史数据，未通过线上干预实验验证经营增益。

## 本地运行

建议使用 Windows、Python 3.12 和 Node.js 20 或 22。已验证环境为 Python 3.12.4 与 Node.js 22.23.4。后端使用 FastAPI、DuckDB、pandas 和 scikit-learn；前端使用 React、TypeScript、Ant Design 和 ECharts。依赖更新与版本约束见 [口径与方法说明](docs/methodology.md#6-运行环境与依赖更新)。

1. 从 [Kaggle · Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) 下载原始数据。将九个 CSV 直接解压到仓库根目录下的 `data/raw/`，文件名见 [表头模板](templates/olist/)。请保留原编码和文件名。模板不包含数据。
2. 在仓库根目录打开 PowerShell，执行以下命令。推荐先安装已验证的锁定依赖 `backend/requirements.lock.txt`（`backend/requirements.txt` 仅保留最低版本约束）。首次初始化会从 CSV 建库、构建评价事件与预测时点表，并在本地训练三个版本的模型，可能需要数分钟。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements.lock.txt
.venv\Scripts\python.exe bootstrap.py
.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

3. 在另一终端从仓库根目录启动前端；开发模式通过 Vite 代理访问 `http://127.0.0.1:8000` 的后端 API。

```powershell
cd frontend
npm ci
npm run dev
```

打开 [经营工作台](http://127.0.0.1:5174/olist/workbench) 或 [API 文档](http://127.0.0.1:8000/docs)。

4. 构建后预览（端口与开发配置统一为 `4173`，预览服务同样代理 `/api` 到后端 `8000`）：

```powershell
cd frontend
npm ci
npm run build
npm run preview
```

打开 [构建版预览](http://127.0.0.1:4173/olist/workbench)。再次启动只需运行后端和前端启动命令。重新建库前先停止服务。PDF 中文导出优先使用 Windows 中文字体，也可通过环境变量 `OLIST_CJK_FONT` 指定支持中文的 TrueType 字体。

## 三分钟体验

1. 在「经营诊断」对照延迟订单的差评率与差评贡献度。
2. 在「订单风险」查看签收前逾期分流与签收后回访名单。在「策略实验室」选择 2018-08-30、容量 100，对比不同策略的入选原因。
3. 在「商家治理」查看同行基准与候选池覆盖上限（W3 仅 38.67%）。在「策略实验室」分别保存「调查10家／调查20家／调查30家」的同策略方案，对比历史覆盖与未来覆盖。
4. 在「报告中心」生成策略比较报告，查看入选原因、覆盖限制与有条件的扩容建议。使用「数据管理」创建独立副本后，可预览增量、确认更新、回滚版本。

### 一次完整操作的演示路径

1. 在「策略实验室」选择「商家调查资源分配」，设定调查容量 10 / 20 / 30 家并分别保存为「调查10家／调查20家／调查30家」。

![策略实验室入口](assets/standalone-lab.png)

2. 选中三套方案进行比较，查看历史覆盖率与 W1 未来覆盖率：20 家已达 88.97%，扩至 30 家未来覆盖增量为 0.00pp；再结合「商家治理」的 W3 候选池覆盖上限 38.67%，判断是否先更新候选池而非直接扩容。
3. 在「报告中心」选择策略比较报告并生成 PDF / Excel / CSV，快照保留方案保存时的口径；随后在「数据管理」创建独立副本，预览增量、确认更新、回滚版本，验证旧报告不受影响。

![报告中心与已生成报告](assets/standalone-reports.png)

## 工程与验证

| 路径 | 内容 |
| --- | --- |
| `analytics/` | 清洗、履约诊断、订单生命周期、商家治理、策略回放 |
| `models/` | 模型训练、特征处理、时间外验证、导出 |
| `backend/app/` | 接口、数据版本、方案存储、报告快照 |
| `frontend/src/` | 七个业务页面和公共组件 |
| `docs/` | 评价去重主口径、观察窗、容量与指标方法说明 |
| `tests/` | 独立版业务基准、时间边界、策略一致性、报告中心与数据管理测试 |

初始化后使用 `python -m pytest tests -q` 运行测试。在 frontend 目录使用 `npm run build` 检查类型并构建前端，用 `npm run preview` 验证构建版 API 代理。本项目面向本地演示，未提供公网访问所需的用户认证和权限控制。

## 数据与许可

源码沿用 [MIT License](LICENSE)。数据由 Olist 提供，使用与再分发请遵循 Kaggle 数据页所列授权。示例报告和截图基于该公开数据的聚合分析，数据授权独立于代码许可。仓库不含原始数据、数据库、模型权重或用户上传记录。
