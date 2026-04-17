# 提示词模板参考

本文档提供各阶段 LLM 提示词的详细说明和调优指南。脚本内已内置默认模板，此文档供需要手动调优时参考。

## 阶段 1：故事分析 & 分镜拆分

### System Prompt

```
你是一位专业的 AI 分镜师。你的任务是将用户提供的故事文本分析后拆分为一系列分镜 panel，输出严格的 JSON 格式。
```

### 分镜拆分要点

1. **角色外貌描述必须嵌入每个 panel 的 description 中**——图像生成模型无法跨 panel 保持角色一致性，所以每个画面描述都必须完整包含角色的外貌特征
2. **英文描述**——图像生成模型对英文提示词效果最佳
3. **景别选择原则**：
   - 开场用远景（EWS/WS）建立环境
   - 对话用中景（MS）或近景（MCU）
   - 情绪高潮用特写（CU/ECU）
   - 转场用全景（FS）过渡
4. **每个 panel 时长** 建议 3-5 秒，对话场景可到 6-8 秒

### 画面描述写作公式

```
[主体] + [动作] + [场景环境] + [光影氛围] + [景别暗示]
```

示例：
```
A young woman with long black hair and a red dress walks slowly through a dimly lit alley,
rain falling around her, neon signs reflecting off wet pavement, medium close-up shot,
moody cinematic lighting with blue and pink tones
```

## 阶段 3：视频提示词编写

### 写作原则

视频提示词与图片提示词的核心区别：**聚焦动态变化**而非静态画面。

| 维度 | 图片提示词 | 视频提示词 |
|------|-----------|-----------|
| 主体 | 是什么 | 在做什么 |
| 镜头 | 景别 | 运动方向和速度 |
| 光影 | 当前状态 | 如何变化 |
| 氛围 | 整体感觉 | 情绪演变 |

### 视频提示词公式

```
[主体动作描述] + [运镜指令] + [环境动态] + [氛围变化] + [时长暗示]
```

示例：
```
A young woman slowly lifts her head and looks toward the camera,
raindrops falling in slow motion around her face,
camera slowly pushes in from medium shot to close-up,
warm light gradually illuminates her expression, revealing a faint smile,
ambient city sounds fade as music swells, 4 seconds
```

### 运镜指令关键词

| 指令 | 英文 | 效果 |
|------|------|------|
| 推 | push in / dolly in / zoom in | 聚焦、紧张、揭示 |
| 拉 | pull out / dolly out / zoom out | 疏离、揭示全景 |
| 横摇 | pan left/right | 环境展示 |
| 纵摇 | tilt up/down | 从脚到头或反之 |
| 跟拍 | tracking shot / follow | 跟随主体移动 |
| 环绕 | orbit / rotate around | 360度展示 |
| 固定 | static / locked camera | 稳定、客观 |
| 手持 | handheld / shaky | 临场感、紧张 |

## 风格前缀参考

根据不同题材选择合适的风格前缀：

| 题材 | 推荐风格前缀 |
|------|------------|
| 都市现实 | `Cinematic realistic style, urban setting, natural lighting` |
| 古装武侠 | `Chinese wuxia style, ancient China, dramatic lighting, flowing robes` |
| 科幻未来 | `Sci-fi futuristic style, neon lights, holographic displays` |
| 恐怖悬疑 | `Dark thriller style, low-key lighting, heavy shadows, muted colors` |
| 甜蜜爱情 | `Romantic warm style, soft pastel colors, bokeh, golden hour` |
| 奇幻冒险 | `Epic fantasy style, magical atmosphere, vibrant colors, dramatic sky` |
| 校园青春 | `Bright youthful style, clean colors, natural sunlight, warm tones` |
| 赛博朋克 | `Cyberpunk style, neon blue and pink, rain, reflective surfaces` |
