# FIP Quant 2.0 · 研究核心版

本交付按指定范围实现前端、后端、数学研究和云浏览器验收。不含 Windows 安装程序、证券账户、交易、AI 网关、自动采集、正式模型发布或自动实盘预测。

## Windows 使用
1. 解压到可写文件夹。电脑需要 **64 位 Python 3.12** 和 Windows Python Launcher（`py -3.12`）。
2. 双击 **Start-Windows.cmd**。首次安装 Python 依赖需要联网；前端已预编译，无需安装 Node。终端提示启动后，用浏览器打开 **http://127.0.0.1:8790/**。
3. 任选一只股票点击「同步行情」，然后选周期并点击「运行回测」。结果可在「历史验证」比较，或在「模型实验室」查看版本与记录。关闭终端会停止服务。
4. 之后可断网读取及回测已保存的日线。在系统设置可导入七列 UTF-8 CSV：`date,open,high,low,close,volume,adj_close`。请使用真实且正确复权的数据；CSV 由用户核实。ZIP 不分发第三方行情明细或库文件。

## 研究口径
数据抓取：Yahoo Finance 日线候选接口，BILI 与 600487.SS，基准为 QQQ 与沪深300ETF（510300.SS，指数代理）。单次手动同步，非实时、无 SLA；源站不可用时保留旧快照。过滤未收完、停牌无量、非法 OHLC；有缺口不压缩成一日，不对后者承诺实时交易。按 Nasdaq 与上交所日历识别完成日与目标日。中国日历未来节假日覆盖取决于所装版本，不在日历范围内时不输出日期。单个研究是收盘锚点的回测参考，不冒充历史上实际生成的盘前预测。复权日线为当前供应商历史版本，非当年的逐日供应商快照；没有逐笔核对公司行动，不是全功能点时数据仓库。
模型：M00 零收益基线；M01 量价 Elastic Net；M02 同市场代理 Ridge；M04 梯度提升树及融合。Logistic 和校准概率独立于方向收益估计；80% 区间是历史残差分位数和滚动波动缩放的名义区间。M03 无事件数据，不参与；基本面与政策亦未有训练数据。按时间切分训练、校准、滚动留出，限制各次拟合使用已知标签；周期大于一日的观察仍可能相互重叠。历史模拟不能证明将来有用或真实成交；图中的等价价格不是投资建议。

## 开发与复现
- Python：`python -m pip install -r requirements.txt`；`python -m uvicorn backend.app:app --host 127.0.0.1 --port 8790 --no-proxy-headers`。
- 前端：Node 20.19+ 或 22.12+；`npm ci && npm run build`。
- 测试：`python -m unittest discover -s tests -v`。API 在 `/api/openapi.json`，`/api/docs` 的 Swagger UI 需要外部脚本。SQLite 位于 `data/fip.sqlite3`，备份时先关闭服务。
- 验收报告：`docs/QA.md`。Windows 启动脚本已附，**没有在 Windows 真机运行**。
