# FIP Quant 2.0 · 研究核心版

V0.3-alpha 提供本机行情、回测、公开情报和 OpenAI 兼容网关。哔哩哔哩和亨通光电是默认示例。可在本机添加、保存和切换自选 A 股或美股。

## Windows 使用
1. 解压到可写文件夹。电脑需要 **64 位 Python 3.12** 和 Windows Python Launcher（`py -3.12`）。
2. 双击 **Start-Windows.cmd**。首次安装 Python 依赖需要联网；前端已预编译，无需安装 Node。终端提示启动后，用浏览器打开 **http://127.0.0.1:8790/**。
3. 在「关注标的」点击「添加股票」，选择美股、上交所、深交所或北交所，输入股票代码，名称选填。选择「添加并选中」后，股票保存在本机，随时可从侧栏切换。选中股票后点击「同步行情」，然后选周期并点击「运行回测」。历史验证和模型实验室会显示当前股票的结果。关闭终端会停止服务。
4. 之后可断网读取及回测已保存的日线。在系统设置可导入七列 UTF-8 CSV：`date,open,high,low,close,volume,adj_close`。请使用真实且正确复权的数据；CSV 由用户核实。ZIP 不分发第三方行情明细或库文件。
5. 在「市场情报」选择股票并点击「同步情报」。每个来源都会显示返回条数或失败原因。`/intel` 也可直达这一页。SEC 的公司提交索引需要启动进程前设置 `FIP_SEC_CONTACT`，使用自己的有效联系邮箱。
6. 在「系统设置」的「AI API 管理」中填写服务商地址及 Key。模型可以发现或手动输入，配置和凭据在刷新时清空。测试连接和事件分析由用户手动触发，服务商可能按用量收费。

## 研究口径
数据抓取：股票日线使用 Yahoo Finance，基准为 QQQ 与沪深300ETF（510300.SS，指数代理）。沪深300ETF 可尝试腾讯公开行情作为备用来源。新标的能否在线同步取决于供数覆盖，可以导入真实 CSV。过滤未收完、停牌无量、非法 OHLC，有缺口的区间不压缩成一日。按美国、内地交易日历识别完成日与目标日。中国日历未来节假日覆盖取决于所装版本。回测以收盘为锚点，复权日线使用当前供应商历史版本。公司行动尚待逐笔复核。自选股的情报使用公司名或股票代码查找公开索引，官方披露入口按当前股票切换。
模型：M00 零收益基线；M01 量价 Elastic Net；M02 同市场代理 Ridge；M04 梯度提升树及融合。Logistic 和校准概率独立于方向收益估计；80% 区间是历史残差分位数和滚动波动缩放的名义区间。M03 无事件数据，不参与；基本面与政策亦未有训练数据。按时间切分训练、校准、滚动留出，限制各次拟合使用已知标签；周期大于一日的观察仍可能相互重叠。历史模拟不能证明将来有用或真实成交；图中的等价价格不是投资建议。

## 开发与复现
- Python：`python -m pip install -r requirements.txt`；`python -m uvicorn backend.app:app --host 127.0.0.1 --port 8790 --no-proxy-headers`。
- 前端：Node 20.19+ 或 22.12+。运行 `npm ci`，再运行 `npm run build`。若 Windows 默认配置加载报 `spawn EPERM`，可用 `npm run build -- --configLoader runner`。
- 测试：`python -m unittest discover -s tests -v`。API 在 `/api/openapi.json`，`/api/docs` 的 Swagger UI 需要外部脚本。SQLite 位于 `data/fip.sqlite3`，备份时先关闭服务。
- 本轮见 [V0.3-alpha 验收报告](docs/QA-v03-alpha.md) 和 [开发进度](docs/PROGRESS-v03-alpha.md)。原研究核心版的验收历史见 [QA.md](docs/QA.md)。
