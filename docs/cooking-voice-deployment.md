# 做菜模式免提语音唤醒部署与真机验收指南

Culina 做菜模式支持「小灶小灶」端侧免提语音唤醒（方案 A）：唤醒检测与 Silero VAD 运行在浏览器 Web Worker 内的单线程 SIMD WASM 中，识别与播报复用 Culina 现有家庭 STT/TTS 能力，模型二进制不提交到 Git 仓库。

## 1. 前置条件

1. 站点通过 **HTTPS** 访问（浏览器 `navigator.mediaDevices` 与 `crypto.subtle` SHA-256 校验均要求安全上下文）。
2. 在 Culina 家庭模型设置中已配置可用的 **语音识别（STT）** 模型；建议同时配置 **语音播报（TTS）** 模型以获得完整免提体验。

## 2. 准备 `/voice-models/v1/` 离线模型包

模型目录需包含以下 8 个文件以及对应的 `manifest.json`：

- `sherpa-onnx-kws-vad.js` 与 `sherpa-onnx-kws-vad.wasm`（单线程 SIMD 统一引擎）
- `encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx`
- `decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx`
- `joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx`
- `tokens.txt`
- `keywords.txt`（默认包含「小灶小灶」主拼写与声调容错行，无行内 `#threshold` 覆盖以便运行时抗噪档位生效）
- `silero_vad.onnx`（Silero VAD v5）

### 2.1 编译单线程 SIMD 统一 WASM（仅首次或升级 `sherpa-onnx` 版本时）

```bash
OUT_DIR=./voice-models/v1 ./scripts/build-sherpa-wasm-kws-vad.sh
```

### 2.2 放置中文 KWS 与 Silero VAD 模型并生成 SHA-256 清单

将 `sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`（int8 版）与 `silero_vad.onnx` 放入 `./voice-models/v1/` 后执行：

```bash
node frontend/scripts/fetch-voice-models.mjs --out ./voice-models/v1 --manifest-only
node frontend/scripts/fetch-voice-models.mjs --out ./voice-models/v1 --verify-only
```

若团队已有内网静态镜像，可直接拉取并生成清单：

```bash
VOICE_MODEL_BASE_URL=https://mirror.example/voice-models/v1 \
  node frontend/scripts/fetch-voice-models.mjs --out ./voice-models/v1 --write-default-keywords
```

> 后续如需微调「小灶小灶」唤醒词或增加发音变体，直接修改 `keywords.txt` 并重新执行 `--manifest-only` 即可，无需重编译 WASM。

## 3. 容器挂载部署（推荐）

参考 `deploy/compose.voice-models.example.yml`，将模型目录以只读方式挂载到 `frontend` 容器的 `/usr/share/nginx/html/voice-models`：

```yaml
services:
  frontend:
    volumes:
      - /path/to/voice-models:/usr/share/nginx/html/voice-models:ro
```

`frontend/nginx.conf` 已内置：

- `script-src 'self' 'wasm-unsafe-eval'`（支持 WebAssembly，未放开 `'unsafe-eval'`）；
- `/voice-models/vN/*.{wasm,onnx,js}` 长期不可变强缓存；
- `/voice-models/`（`manifest.json` / `keywords.txt`）5 分钟重验缓存；
- `/worklets/` 同源 `AudioWorklet` 静态路由。

若未挂载模型目录，前端会在用户点击开启时温和提示未安装离线唤醒模型，不影响手动语音提问及其他任何功能。

## 4. 真机厨房验收清单

建议在 **iPhone Safari（含主屏幕 PWA）**、**iPad Safari** 与 **Android Chrome** 上分别核验：

| 验收项 | 预期表现 |
| --- | --- |
| 首次下载与二次开启 | 首次展示百分比进度并写入 `CacheStorage`；二次进入做菜页 `< 500ms` 秒开 |
| 连说与两段说 | 「小灶小灶，下一步」与「小灶小灶」→ 听到叮 →「计时五分钟」均准确触发 |
| 7 秒连续追问窗 | 小灶播完回复后胶囊切至「可继续说话…」，7 秒内直接追问无需再喊「小灶小灶」 |
| 油烟抗噪档位 | 开启抽油烟机时在小灶面板切换「油烟抗噪」，阈值即时生效且刷新页面保持记忆 |
| 高危动作拦截 | 喊「我做完了」「重置进度」「删除计时器」「加入购物清单」均只弹确认、不静默执行 |
| 切后台与中断恢复 | 切后台/来电立刻显示「已暂停 · 点此恢复」；回前台后一键恢复或安卓自动恢复 |
| 退出与完成烹饪释放 | 退出做菜页或点击「完成烹饪」后 `<= 500ms` 浏览器红点/麦克风图标熄灭 |
