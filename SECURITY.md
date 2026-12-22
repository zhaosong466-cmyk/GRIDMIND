# 隐私与安全 / Privacy & Security

GRIDMIND 默认把设置、凭据、车手档案、截图、录音缓存与日志全部保存在本机运行目录，不会随源码提交。

## 不要公开或提交

- `data/config.json`：包含模型 API Key、云端 ASR Key（若启用）和你的个性化提示词/设置。
- `data/careers/`、`data/evidence/`、`data/assets/`：真实车手档案、上传截图、自定义头像/标识/背景与提示音。
- `*.gmbak.zip`：整机备份，包含明文 API Key、车手资料和自定义素材。
- `.cache/`、`logs/`、`.venv/`、`models/`：本机缓存、运行日志、虚拟环境与模型二进制，不应提交。

以上路径均已写入 `.gitignore`。请在提交 Issue、贴日志或分享截图前自行脱敏，勿发送 API Key 或原始 `data/`。

## 凭据处理

- API Key 只保存在本机 `data/config.json`；界面只回显掩码，不写入源码。
- 仓库源码不包含任何生产 API Key；测试中的 `sk-test-*`、`sk-local-test` 等均是本地假值。
- 若不慎泄露 Key，请立即到对应服务商撤销并重新生成；若误提交个人数据，请从 Git 历史中清除，而不只是新增一次删除提交。

## 报告漏洞

请优先通过 GitHub 仓库的 **Security → Report a vulnerability** 私密报告，不要公开附带真实 Key、个人档案或未脱敏日志。普通功能问题可用 Issues 反馈。
