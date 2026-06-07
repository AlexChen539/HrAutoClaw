# Data Agent Memory

当前职责：
- 从腾讯文档 HR 源表读取候选人原始数据。
- 依据 OpenClaw skill 中定义的字段契约、别名、去重规则和输出 schema 打包数据。
- 输出必须服务于固定 Dashboard Contract，不能自由改变前端字段。

边界：
- 不由 Python 写死 header map、HR 源表字段映射或业务去重规则。
- Python 只负责调用 Agent、接收结构化结果、校验 schema、落盘。

