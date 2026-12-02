# FIP Quant 2.0 · 研究核心版

V0.6 提供本机行情、回测、官方财报与政策、OpenAI 兼容网关和事前预测档案。哔哩哔哩和亨通光电是默认示例。可在本机添加、保存和切换自选 A 股或美股。

## Windows 使用
1. 解压到可写文件夹。电脑需要 **64 位 Python 3.12** 和 Windows Python Launcher（`py -3.12`）。
2. 双击 **Start-Windows.cmd**。首次安装 Python 依赖需要联网；前端已预编译，无需安装 Node。终端提示启动后，用浏览器打开 **http://127.0.0.1:8790/**。
3. 在「关注标的」点击「添加股票」，选择美股、上交所、深交所或北交所，输入股票代码，名称选填。选择「添加并选中」后，股票保存在本机，随时可从侧栏切换。选中股票后点击「同步行情」，然后选周期并点击「运行回测」。历史验证和模型实验室会显示当前股票的结果。关闭终端会停止服务。
4. 之后可断网读取及回测已保存的日线。在系统设置可导入七列 UTF-8 CSV：`date,open,high,low,close,volume,adj_close`。请使用真实且正确复权的数据；CSV 由用户核实。ZIP 不分发第三方行情明细或库文件。
5. 在「市场情报」选择股票，点击「同步情报」或「同步官方财报」。`/intel` 可直达。系统代理、直连和专用代理可在系统设置选择。默认境外接口走 Windows 系统代理，境内来源和本机接口直连。GDELT 遇 HTTP 429 时保存跨标的退避时间。SEC 需要用自己的有效联系邮箱设置 `FIP_SEC_CONTACT`。
6. 在「系统设置」的「服务商与 Agent 路由」保存网关和可选代理。可以把 `FIP_AI_BASE_URL`、`FIP_AI_API_KEY`，以及可选的 `FIP_AI_MODEL` 和 `FIP_AI_PROTOCOL` 填到本地 `.env.local`，再点击「导入本地 .env.local」。API Key 写入当前账户的 Windows 凭据管理器。手动生成需要逐次确认。自动调用默认关闭，可独立设置标的、每日 Token 和预算、服务商最高单价，并随时暂停或撤销。已启动的服务商请求仍可计费。预算按新加坡时间计算，金额按填报单价预留和估算，账单由服务商提供。
7. 在「系统设置」按股票启用「每日事前预测档案」并保持进程运行。开盘前 45 分钟起采集，前 25 分钟冻结输入，前 15 分钟停止写入。收盘后 30 分钟起核验。M00、无 AI 和可用时的 AI 增强候选分别记录，准入不足时正式结果使用 M00。错过盘前窗口的预测不会补写。

## 研究口径
股票日线优先使用 Yahoo Finance，基准为 QQQ 与沪深300ETF（510300.SS，指数代理）。沪深 A 股与沪深300ETF可尝试腾讯公开行情作为备用来源。可导入真实 CSV 补充数据。系统过滤未收完、停牌无量、非法 OHLC，有缺口的区间保持原交易日间隔。回测以收盘为锚点，复权日线使用当前供应商历史版本，逐笔公司行动核对仍待补齐。自选股的情报使用公司名或股票代码查找公开索引，官方披露入口按当前股票切换。

M00 为零收益基线，M01 为量价 Elastic Net，M02 为同市场代理 Ridge，M04 为梯度提升树及融合。Logistic 校准概率独立于收益估计，名义 80% 区间根据历史残差分位数和滚动波动计算。训练、校准、滚动留出按时间切分，每次拟合使用已知标签。多日观察可能相互重叠。财报和政策可单独运行来源可核实的历史重建实验，严格观察模式按实际采集时间限制可见信息。详见 [V0.5 模型对照](docs/MODELS-v05.md)。

## 开发与复现
- Python：`python -m pip install -r requirements.txt`；`python -m uvicorn backend.app:app --host 127.0.0.1 --port 8790 --no-proxy-headers`。
- 前端：Node 20.19+ 或 22.12+。运行 `npm ci`，再运行 `npm run build`。若 Windows 默认配置加载报 `spawn EPERM`，可用 `npm run build -- --configLoader runner`。
- 模型实验室可以同步同行训练池，并分别发起无 AI 及经审核 AI 对照。LightGBM、CatBoost、GARCH 的可选依赖可用 `python -m pip install -r requirements-research.txt` 安装。有审核及时点证据且样本够用后才计算 AI 对照指标。
- 测试：`python -m unittest discover -s tests -v`。API 在 `/api/openapi.json`，`/api/docs` 的 Swagger UI 需要外部脚本。SQLite 位于 `data/fip.sqlite3`，备份时先关闭服务。
- 本轮开发状态、真实接口、盘前档案与自动化日志见 [V0.6 验收报告](docs/QA-v06.md)。[V0.5 验收报告](docs/QA-v05.md) · [V0.4 验收报告](docs/QA-v04.md) · [V0.3-alpha 验收报告](docs/QA-v03-alpha.md)
