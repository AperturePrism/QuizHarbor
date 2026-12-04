# QuizHarbor

<img src="docs/images/logo.png" width="72" align="right" alt="QuizHarbor logo">

> 本地优先的 AI 题库服务：**缓存 → 外部题库 → 大模型**，三级兜底，答案自动沉淀。

![CI](https://github.com/AperturePrism/QuizHarbor/actions/workflows/ci.yml/badge.svg)
![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![Tests](https://img.shields.io/badge/tests-478%20passing-brightgreen)

**[在线文档](https://apertureprism.github.io/QuizHarbor/)** —— 部署、配置、对接 OCS、API 参考等完整文档。

![QuizHarbor](docs/images/banner.png)

为 [OCS](https://pages.zaizhexue.top/) 提供答案的本地题库服务。优先查本地
SQLite 缓存，未命中再问外部题库，最后才调用任意 OpenAI 兼容大模型接口，
并把答案写回本地 —— 库越用越厚，重复的题不再花 token。

![查询链路](docs/images/architecture.png)

```
OCS 问一道题
  └─ QuizHarbor  /api/query          ← 只配这一个地址
       ├─ [1] 本地缓存    命中 → 返回（毫秒级，免费）
       ├─ [2] 外部题库    命中 → 返回 + 落库
       ├─ [3] AI 兜底     命中 → 返回 + 落库
       └─ 都没答上 → code=0，OCS 显示 msg
```

自带一个网页管理台：统计、题库增删改查、导入导出、外部题库管理、链路自测。

## 目录

- [快速开始](#快速开始) · [快速对接 OCS](#快速对接-ocs)
- [工作原理](#题干归一化跨平台匹配)：[题干归一化](#题干归一化跨平台匹配) / [答案有效性](#答案有效性判定) / [格式校验与对齐](#答案格式校验)
- [导入题库](#导入题库csv--excel) · [批量拉题](#从其他题库批量拉题) · [外部题库兜底](#外部题库兜底提升命中率)
- [配置](#配置) · [运行](#运行) · [WebUI](#webui) · [API](#api)
- [测试](#测试) · [目录结构](#目录结构) · [生产部署](#生产部署)（[Docker](#docker推荐) / [systemd](#systemd)）

## WebUI 一览

| 概览 | 题库 |
:---:|:---:
![概览](docs/images/dashboard.png) | ![题库](docs/images/questions.png)
**对接 OCS** | **导入 / 导出**
![对接 OCS](docs/images/ocs.png) | ![导入导出](docs/images/import.png)
**测试台** | **配置**
![测试台](docs/images/playground.png) | ![配置](docs/images/settings.png)

> 各页面的功能细节、键盘快捷键见[文档站 · WebUI 指南](https://apertureprism.github.io/QuizHarbor/webui.html)；
> 常见报错（连接失败 400 / 答案不匹配 / 忘了 token 等）见 [FAQ / 故障排查](https://apertureprism.github.io/QuizHarbor/faq.html)。

## 特性

- **一键对接 OCS** — 内置题库配置生成器，复制即用；带链路自测和 `@connect` 提示
- **三级兜底** — 本地缓存 → 外部题库 → AI，每一层命中都会落库
- **自定义 AI 接口** — 不绑定任何厂商，`base_url` + `model` + `api_key` 全部可配
- **本地缓存** — AI 答案自动入库，同题二次查询直接命中，不再消耗 token
- **来源优先级** — AI 答案不会覆盖导入 / 手工录入的验证答案
- **题干归一化** — 自动忽略题型前缀、题号、章节标注、末尾标点、全半角差异，跨平台同一道题能匹配上
- **答案对齐** — 简称自动还原成选项原文，判断题「正确/错误」自动归一成「对/错」
- **图片题识别** — 配置多模态模型后，OCS 传来的图片题直接识图作答
- **批量拉题工具** — `tools/pull_bank.py` 从其他题库 API 拉题、导入、统计命中率，带限速与断点续跑
- **CSV / Excel 导入** — 自动识别 UTF-8 / GBK 编码，支持分列选项（选项A/B/C/D）、字母答案自动转换、列映射向导
- **WebUI 管理台** — 统计图表、题库增删改查、行内编辑、批量操作、深色/浅色主题、快捷键
- **热更新** — 改配置无需重启进程
- **Token 鉴权** — 管理接口与面板可加访问控制，`/api/query` 保持开放给脚本

## 快速开始

```bash
git clone https://github.com/AperturePrism/QuizHarbor.git
cd QuizHarbor
pip install -r requirements.txt
cp config.example.json config.json    # 填 api_key 等
python main.py
```

启动后打开 `http://<本机IP>:5000/`，进「对接 OCS」页复制配置即可。

## 快速对接 OCS

1. 启动服务，浏览器打开 `http://<本机IP>:5000/`
2. 进「对接 OCS」页，点「复制配置」
3. 打开 OCS → 设置 → 题库配置，粘贴保存
4. 如果请求被拦，按页面提示往脚本头部加一行 `@connect`
5. 用页面底部的「链路自测」确认通了，再去答题

> **别用 `127.0.0.1`。** OCS 脚本跑在你自己的浏览器里，配的地址必须是这台机器
> 在局域网里的 IP（例如 `http://192.168.1.100:5000`）。服务装在同一台机器上时，
> 用 `http://127.0.0.1:5000` 打开管理台会自动推断成回环地址，页面会给出警告。

## 题干归一化（跨平台匹配）

同一道题在不同平台上的写法差别很大：

```
【单选题】1+2 = ?
1+2=?
1. 1+2 = ?
第1题 1+2 = ?
1＋2＝？
1+2 = ?（  ）
```

不做处理的话，精确匹配会把它们当成六道不同的题，每次都去问 AI。归一化后
都变成 `1+2=`，直接命中缓存。

**处理规则**：剥掉题型前缀（`【单选题】`）与题号（`1.` / `第2题` / `(3)`）、
去掉末尾的**章节标注**（`（第一章 中国国防）`）与作答区（`（ ）` / `___`）、
全角转半角、去空白与装饰性标点、统一小写。

**语义敏感**：`下列哪个正确` 与 `下列哪个不正确` 不会被合并；`HTTP端口` 与
`HTTPS端口` 也不会 —— 只有确实等价的写法才合并。

实现见 `utils/normalize.py`，数据库用 `question_norm` 列 + 索引。
**升级旧库时自动回填**，无需手工操作。归一化规则本身升级时，
启动会按 `app_meta.norm_algo_version` 自动全表重算一次（否则旧键和新键对不上）。

> **章节标注为什么必须剥掉**：题库文件普遍在题干末尾带 `（第一章 中国国防）`
> 这类标注，而答题页面从不显示。不剥的话，同一道题在库里和页面上是两个
> 不同的归一化键 —— 实测一份 307 题的题库因此**一条都没命中**。


### 相似匹配（谨慎使用）

「导入 / 导出」页的「查重 / 相似匹配」可以找出措辞相近的题目，但**只用于人工核对**。
中文题干的前后缀高度雷同，字符相似度会误判 —— 实测 `德国的首都在哪里` 与
`韩国的首都在哪里` 相似度 0.86，比与 `德国首都在哪里` 的 0.77 还高。

所以相似匹配**不参与自动答题**，只有归一化后的精确等价才用于查询。

## 答案有效性判定

AI 返回的内容不一定都是答案。有两类必须区分：

| 情况 | 例子 | 处理 |
|:---|:---|:---|
| 接口/模型失败 | `API调用失败: HTTP 401` | 不缓存，`code=0` |
| 模型拒绝作答 | `无法作答` / `抱歉，我无法回答` | **不缓存**，`code=0`，`msg` 透出原因 |
| 正常答案 | `北京` / `封装###继承###多态` | 缓存并返回 |

**为什么拒答也不能缓存**：一旦写进库，这道题以后每次查询都命中那条无用的
「无法作答」，再也不会去问 AI —— 相当于永久污染。

判定做得很保守，因为误判代价不对称：漏判会污染缓存，误判会把正确答案丢掉，
后者对用户更糟。所以只认「很短的回复 + 整体等于某拒绝短语」，
`这句话表达了作者无法确定的心情` 这类正常答案不会被误伤。

实现在 `utils/aiAnwser.py` 的 `is_error_answer()`，
回归测试见 `tests/test_answer_validity.py`。

## 答案格式校验

选择题在 OCS 里必须返回**选项内容**，返回字母或不带选项的编号文本都会导致
OCS 提示「⚠️ 给出的答案和选项不匹配」。

本服务在**两个位置**做校验：

| 位置 | 行为 |
|:---|:---|
| 写入缓存前 | 格式不合格的答案不入库（避免污染） |
| 缓存命中时 | 格式不合格就跳过缓存、重新问 AI（自愈） |

### 三档匹配

题库之间标点和写法经常不一致，逐字比对会误判。所以按三档判断，
命中任一即视为合格：

1. **精确**：答案等于某个选项（去掉 `A.` 前缀后）
2. **归一化**：去标点/书名号/空白后互相包含
   （`宪法` ↔ `《中华人民共和国宪法》`）
3. **多段**：多选/多空，每段都能在选项里找到

依然会被拒绝的：

- 纯字母答案（`C`）—— OCS 选项没有 `A.` 前缀时无法映射
- 带编号前缀（`1、防护系统`）—— 言溪等题库的格式
- 与选项语义不符（答案 `错` 配选项 `日本/印度/俄罗斯/美国`）

选项支持**换行、竖线、分号**分隔；也会按**字母前缀**拆分
（`A.tuple B.list C.str D.frozenset`）。不会按空格拆——那会把
`A. New York B. Los Angeles` 拆碎。

### 答案对齐选项（简称 -> 全称）

题库返回的常是**简称**，而页面选项是**全称**：

```
答案：  《兵役法》
选项：  《中华人民共和国兵役法》     Dice 相似度仅 0.364
```

OCS 用 **Dice 相似度（阈值 0.6）** 把答案匹配到页面选项
（源码见 `resolveSingle` 里的 `answerSimilar`）。0.364 低于阈值，
**答案点不上去** —— 界面显示「答案和选项不匹配」。

所以本服务在返回前会把答案**对齐成实际选项的原文**：

```
《兵役法》  ->  《中华人民共和国兵役法》
宪法       ->  《中华人民共和国宪法》
扩张型      ->  扩张型国防
```

对齐只在**能唯一确定**时做；匹配不到或有多个候选时原样返回 ——
猜错比不猜更糟。多段答案（多选/多空）逐段对齐，**有一段对不上就整体不替换**，
避免把多段答案截断成一段。

**顺序很重要**：必须先在存储格式（`###`）上对齐，再换成发送格式（`#`）。
反过来的话，多段答案会被当成一整段，对齐直接失效 —— 单选没事，
多选的「简称 -> 全称」整条链路是断的。

### 判断题答案归一

题库里常存「正确 / 错误」，而页面选项是「对 / 错」。两者 Dice 相似度为 0，
**答案点不上去**。所以返回前会把判断题答案归一成页面选项的原文：

```
正确 / √ / T / true  ->  对
错误 / × / F / false ->  错
```

只在**选项确实是「对/错」两项**时才替换；其余情况原样返回，不会误伤普通选择题。

`raw=1` 可跳过对齐，拿存储层的原始格式（排障用）。

### 批量修复历史数据

早期导入只带了题干和字母答案（选项信息已丢失），或者上游题库返回了
格式不符的内容。用这个工具重新问 AI 拿正确答案：

```bash
# 预览（默认 dry-run，只列出问题记录）
python tools/fix_answers.py --base http://192.168.1.100:5000 --token 你的token

# 先修 3 条确认质量
python tools/fix_answers.py --apply --limit 3 --delay 1 \
    --base http://192.168.1.100:5000 --token 你的token

# 全部修复
python tools/fix_answers.py --apply --delay 1 \
    --base http://192.168.1.100:5000 --token 你的token

# 不加 --base 则操作本地库
python tools/fix_answers.py --apply
```

修完会自动复核并报告剩余数量。**建议先备份数据库。**

## 导入题库（CSV / Excel）

「导入 / 导出」页的四步向导支持两种选项写法，**自动识别**：

| 写法 | 表头示例 | 处理 |
|:---|:---|:---|
| 单列选项 | `选项`（单元格里换行或 `\|` 分隔） | 直接拆分 |
| **分列选项** | `选项A` `选项B` `选项C` `选项D` | 按字母顺序拼成 `A. xx\nB. yy...` |

**字母答案自动转换**：题库普遍只存字母（`C` / `A,C` / `ABCD`），而 OCS 要求
答案必须是**选项内容**，返回字母会提示「答案和选项不匹配」。导入时会把
`C` 直接转成第三个选项的原文，`A,C` 转成两段用 `###` 连接的选项内容。
转不了的（选项缺失、字母越界）保留原样，由预览页的校验标出来，不猜。

> 转换前的原始字母会留在预览行的 `_raw_answer` 里，落库时自动去掉。

### 来源优先级（AI 不能覆盖验证答案）

不同来源的可信度不同，写入时按优先级决定是否覆盖：

| 来源 | 可信度 | 说明 |
|:---|:---:|:---|
| `manual` | 100 | 人工录入 / 手工修正 |
| `import` | 90 | CSV / Excel 导入的题库 |
| 其他（`ai` / 上游题库） | 10 | 模型或外部题库的即时结果 |

**低可信来源不覆盖高可信来源的答案**。导入的题库答案是对过标准答案的，
让一次模型调用把它改掉等于主动拉低正确率 —— 实测线上库曾有 45 道题
就是这样被 AI 答案盖错的。高可信来源之间仍按后写覆盖（新导入、手工修正生效）。

## 从其他题库批量拉题

`tools/pull_bank.py` 提供完整流程：

```bash
# 1. 导出本地题库的题目清单
python tools/pull_bank.py export-list --out questions.txt

# 2. 向上游题库批量查询（GET，带 token，限速 1 req/s）
python tools/pull_bank.py pull \
    --list questions.txt --out pulled.jsonl \
    --url https://example.com/api/search \
    --param "title={title}" \
    --header "Authorization: Bearer 你的key" \
    --rps 1.0

# POST 形式
python tools/pull_bank.py pull --list questions.txt --out pulled.jsonl \
    --url https://example.com/api/search --method post \
    --param "title={title}" --param "type=single"

# 3. 导入本地题库（会按归一化去重）
python tools/pull_bank.py push --file pulled.jsonl \
    --base http://127.0.0.1:5000 --token 你的token

# 4. 统计命中率
python tools/pull_bank.py verify --list questions.txt \
    --base http://127.0.0.1:5000 --verbose
```

要点：

- **强制限速**，默认 1 req/s（`--rps` 可调，`0` 为不限）。遇到 429 会读
  `Retry-After` 并退避，不会硬冲对方服务。
- **断点续跑**：进度记在 `pulled.jsonl.checkpoint`，中断后重跑会跳过已处理的。
  想强制重跑加 `--no-resume`。
- **结果落盘 JSONL**，每条独立，失败的记录带 `error` 字段，便于单独重试。
- 答案字段自动探测（`answer` / `data` / `result` / `content` 及一层嵌套），
  也可以用 `--jsonpath data.answer` 显式指定。

> **使用前请确认你对目标服务有调用权限，且对方的使用条款允许。**
> 题库内容通常有版权，整库搬运和「答题时查一条」性质不同。
> 工具本身只提供限速与重试，不对目标做任何合法性判断。

## 外部题库兜底（提升命中率）

本地题库答不上来时，依次去外部题库查，**拿到的答案会存进本地库** —— 下次同样
（或写法相近）的题直接命中缓存，不必再问。

```
OCS 问一道题
  └─ <你的服务地址>/api/query   ← 只配这一个地址
       ├─ [1] 本地缓存       命中 → 返回（毫秒级，免费）
       ├─ [2] 外部题库       命中 → 返回 + 落库
       ├─ [3] AI 兜底        命中 → 返回 + 落库
       └─ 都没答上 → code=0，OCS 显示 msg
```

**为什么不让 OCS 直接配多个题库？** OCS 的题库配置是数组，按顺序查，第一个答上来的就停。
如果言溪作为 OCS 的第二个题库，会有两个问题：

1. 言溪返回的答案**不会回写本地库** —— 下次同一题还得再问言溪，本地库永远长不大。
2. 顺序上「本地未命中 → 言溪命中」，AI 兜底就几乎用不上。

放在服务内部就没有这些问题：无论哪一层答上来的，都会落库。

### 管理题库（增删改查）

WebUI「配置 → 外部题库兜底」页可以完全图形化管理，**无需改代码**：

| 操作 | 做法 |
|:---|:---|
| **增** | 点「添加自定义题库」填表单；或点下方内置模板一键添加 |
| **删** | 每行的删除按钮 |
| **改** | 每行的编辑按钮，改地址 / 方法 / 请求头 / 请求体 / 解析方式 |
| **查** | 列表展示所有定义与当前查询顺序 |
| 排序 | 每行的 ↑ ↓ 按钮，顺序即查询顺序 |
| 启停 | 每行的勾选框，禁用的不参与查询 |
| 试查 | 每行的试查按钮；编辑弹窗里还能**用未保存的配置试查** |

「用当前配置试查」是配置新题库时最有用的功能 —— 边改边测，不用先保存再验证。

### 自定义题库的字段

```jsonc
{
    "id": "my-bank",              // 内部标识，留空则按 url 生成
    "name": "我的题库",            // 显示名称
    "url": "https://example.com/api/search",
    "method": "post",             // post | get
    "enabled": true,
    "adapter": "generic",         // 决定怎么解析响应
    "headers": { "Authorization": "Bearer xxx" },
    "body": {
        "title": "{title}",
        "options": "{options}",
        "type": "{type}"
    }
}
```

**占位符**：`{title}` `{options}` `{type}` `{images}` `{suggestion_title}` `{suggestion_options}`
在请求体（或 GET 的查询参数）里会被替换成实际值。GET 时 `body` 里的字段会拼到 URL 上。

**`adapter` 决定怎么从响应里取答案**：

| adapter | 适用 | 解析规则 |
|:---|:---|:---|
| `generic` | 大多数题库 | 依次找 `answer` / `anwser` / `data` / `result` / `content`（含一层嵌套），并识别「未收录」提示 |
| `yanxi` | 言溪 | 认 `code: 1`，清洗多选答案里的换行 |
| `ocs` | 本服务的 `/api/query` | 按本项目的响应格式 |

adapter 名写错时会回退到 `generic`，不会直接失败。

### 用配置文件管理

也可以直接改 `config.json`：

```jsonc
{
    "upstream_enabled": true,
    "upstream_timeout": 15,
    "upstream_banks": [
        "yanxi",
        { "id": "my-bank", "url": "https://example.com/api", "adapter": "generic" }
    ],
    "yanxi_token": "言溪的 token"
}
```

数组里可以混用简写（`"yanxi"`）和完整定义。顺序即查询顺序。

## 图片题与图片识别

### 协议要求

OCS 新版的题库配置需要声明图片支持能力，**缺了会报连接失败（400）**，
并在题库列表里显示「当前题库配置暂不支持图片、公式等题目处理」。

生成的配置里必须包含这四项：

```jsonc
{
    "method": "post",                              // 图片是 base64，GET 拼 URL 会超长
    "headers": { "Content-Type": "application/json" },
    "data": {
        "images": { "handler": "return (env) => env.images" },
        "suggestion_title": "${suggestion_title}",
        "suggestion_options": "${suggestion_options}",
        "v": "2"
    }
}
```

`images` 用的是 OCS 的「自定义字段解析方法」：值是对象且含 `handler` 时，
OCS 会用 `new Function()` 编译它、传入 `env={title,options,type,images,...}`，
取返回值作为实际发送的数据。

### 图片识别

**前提：配置的模型要支持图片输入。** 收到图片后走多模态路径：

```
有图 → 跳过外部题库（它们只认文字）→ 多模态模型 → 答案
无图 → 本地缓存 → 外部题库 → 纯文本模型
```

模型通过 OpenAI 的 `image_url` 格式接收图片：

```json
{"role": "user", "content": [
  {"type": "text", "text": "……题目提示……"},
  {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}
]}
```

**兼容多种 images 形态**（OCS 未公开文档，实测可能是）：

- `["data:image/png;base64,..."]` —— data URI 数组
- `["https://cdn.example.com/a.png"]` —— 图片 URL 数组
- `[{"url": "..."}]` / `[{"base64": "...", "type": "image/png"}]` —— 对象数组
- 裸 base64 会自动补上 `data:image/png;base64,` 前缀

单张图超过 4MB 会被剔除（避免整个请求被上游拒掉），一次最多带 4 张。
模型不支持图片时会返回明确提示，不会静默失败。

> 怎么确认模型支不支持？在「测试台」或「配置 → 测试连通性」跑一次即可；
> 也可以直接用 `data:image/png;base64,...` 试一个 `image_url` 请求。

## 环境要求

- Python 3.8+（推荐 3.11+）

```bash
pip install -r requirements.txt
```

## 配置

```bash
cp config.example.json config.json
```

`config.json` 里有 `api_key` / `admin_token` / `yanxi_token`，**已被 `.gitignore`
排除、不进版本库**。仓库里只放 `config.example.json` 模板。首次启动时若
`config.json` 不存在，服务会自动用模板生成一份。

配置可以编辑 `config.json`，或在 WebUI 的「配置」页里改（推荐，改完即时生效）。

```jsonc
{
    "host": "0.0.0.0",
    "port": 5000,

    // ---- AI 接口 ----
    "base_url": "https://api.siliconflow.cn/v1",   // 填到 /v1 即可，自动补 /chat/completions
    "api_key": "",
    "model": "Qwen/QwQ-32B",

    // 是否发送厂商扩展参数（top_k / stop / response_format / frequency_penalty）
    // 硅基流动、部分中转站: true
    // OpenAI 官方、DeepSeek、Kimi、本地 vLLM / Ollama: false
    "native_params": true,

    "temperature": 0.1,
    "max_tokens": 512,
    "timeout": 30,
    "max_retries": 3,

    // ---- 安全 ----
    "admin_token": "",            // 留空 = 管理接口不鉴权；公网部署务必设置
    "webui_enabled": true,
    "ocs_protect_query": false,   // 是否给 /api/query 也加 token（默认关闭，脚本直连）
    "rate_limit": 0,              // /api/query 每分钟请求数上限，0=不限；公网部署建议 60

    // ---- 导入 ----
    "import_separator": "#",              // 发给 OCS 的多选答案连接符（存储层固定 ###）
    "import_max_bytes": 20971520,         // 单次导入文件上限 20MB

    // ---- OCS 对接 ----
    "ocs_bank_name": "OCS 题库（自建）",   // 显示在 OCS 题库列表里的名字
    "ocs_homepage": "",
    "ocs_public_url": "",                 // 留空则按浏览器访问地址推断；NAS 上建议填局域网 IP

    // ---- 行为 ----
    "cache_ai_answer": true,      // AI 答案自动入库
    "ui_theme": "dark"            // dark | light | auto
}
```

### 常见服务配置

| 服务 | base_url | native_params |
|:---|:---|:---|
| 硅基流动 | `https://api.siliconflow.cn/v1` | `true` |
| 通用中转站 | `https://你的中转地址/v1` | `false` |
| DeepSeek | `https://api.deepseek.com/v1` | `false` |
| 月之暗面 Kimi | `https://api.moonshot.cn/v1` | `false` |
| 阿里通义 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `false` |
| 智谱 GLM | `https://open.bigmodel.cn/api/paas/v4` | `false` |
| OpenAI | `https://api.openai.com/v1` | `false` |
| OneAPI / NewAPI 中转 | `https://你的中转地址/v1` | 视中转实现，先试 `false` |
| 本地 Ollama | `http://127.0.0.1:11434/v1` | `false` |
| 本地 vLLM | `http://127.0.0.1:8000/v1` | 视版本，先试 `false` |

> `native_params: false` 会剔除非标准字段。如果上游报
> `Unrecognized request argument supplied: top_k` 之类的错误，改成 `false` 即可。

### 环境变量覆盖

配置项均可用环境变量覆盖，适合 Docker / systemd 部署：

```bash
OCS_BASE_URL / OCS_API_KEY / OCS_MODEL / OCS_NATIVE_PARAMS
OCS_HOST / OCS_PORT / OCS_ADMIN_TOKEN / OCS_TIMEOUT / OCS_MAX_RETRIES
OCS_RATE_LIMIT / OCS_DATA_DIR
```

## 运行

```bash
python main.py
```

启动后会打印可直接复制到 OCS 的题库配置（数组格式）、`@connect` 提示，以及
WebUI 地址。若监听在 `0.0.0.0` 且没配 `ocs_public_url`，会额外警告
「打印出的 127.0.0.1 对 OCS 无效」。

## WebUI

浏览器打开服务地址即可。**配置了 `admin_token` 时，首屏需输入 token**，之后保存在 localStorage。

页面截图见开头 [WebUI 一览](#webui-一览)。

| 页面 | 功能 |
|:---|:---|
| 概览 | 统计卡、近 14 天入库趋势图、题型分布环形图、最近入库 |
| 题库 | 排序 / 筛选 / 分页、行内双击改答案、详情抽屉、批量删除与导出、重新问 AI |
| 导入 / 导出 | 四步向导：拖放上传 → 列映射与预览校验 → 确认 → 结果；导出 JSON / CSV / Excel |
| 对接 OCS | 生成题库配置（一键复制）、`@connect` 片段、接入清单、浏览器内链路自测 |
| 测试台 | 走完整链路查询、仅测 AI、按题型快速填示例 |
| 配置 | AI 接口、服务与安全、OCS 对接信息、题型维护、清空题库 |

界面支持深色 / 浅色 / 跟随系统三种主题，以及一组键盘快捷键（按 `?` 查看）。

**快捷键**：`/` 聚焦搜索 · `n` 新增题目 · `t` 切主题 · `?` 帮助 · `Esc` 关闭弹窗 ·
`g d`/`g q`/`g i`/`g o`/`g s` 依次跳转概览 / 题库 / 导入 / 对接 / 配置

## API

### 查询（开放，供油猴脚本调用）

```
GET /api/query?title=题目&options=A.xx%0AB.yy&type=single
```

`type` 用 OCS 的取值：`single` / `multiple` / `judgement` / `completion`（也接受中文）。
`options` 用换行分隔，和 OCS 发送的格式一致。

响应同时提供**扁平字段**和**嵌套结构**——前者让官方文档的标准 handler
`res.code === 1 ? [res.question, res.answer] : [res.msg, undefined]` 能原样工作：

```json
{
  "success": true,
  "code": 1,
  "question": null,
  "answer": "答案",
  "msg": "来于本地数据库题库",
  "source": "public",
  "data": {
    "code": 1,
    "data": "答案",
    "msg": "来于本地数据库题库",
    "source": "public",
    "id": 2
  }
}
```

`code` 取值：`1` 有答案 / `0` 未找到（`msg` 会说明原因）/ `-1` 服务端错误。
`source` 取值：`public` / `ai` / `manual` / `import` / `none`。

**多选答案**存储层用 `###` 连接，发给 OCS 时按配置的 `import_separator`（默认 `#`）转换。
加 `&raw=1` 可拿到未经转换的原始格式。
`verbose=1` 会附带 `options` / `type` / `created_at`。

### 其他开放接口

| 方法 | 路径 | 说明 |
|:---|:---|:---|
| GET | `/api/auth` | 无需 token，返回 `{auth_required, webui_enabled, version}`，供前端判断是否显示登录门 |

### 管理（`admin_token` 非空时需鉴权）

鉴权方式三选一：`X-Admin-Token` 头、`Authorization: Bearer <token>`、`?token=<token>`。

| 方法 | 路径 | 说明 |
|:---|:---|:---|
| GET | `/api/config` | 读配置（密钥打码） |
| POST | `/api/config` | 改配置，热更新 |
| POST | `/api/config/test` | 诊断上游连通性 |
| GET | `/api/stats?range=14` | 统计（含 `daily` 趋势与 `by_type` 分布） |
| GET | `/api/ocs/config` | 生成 OCS 题库配置 |
| GET | `/api/questions` | 题库列表（`keyword` / `source` / `type` / `page` / `page_size` / `order`） |
| GET | `/api/questions/filters` | 筛选下拉用的已有题型与来源 |
| GET | `/api/questions/lookup` | 按归一化题干查找，附相似题目（`question` / `limit` / `threshold`） |
| GET | `/api/upstream/banks` | 列出题库定义与内置模板 |
| POST | `/api/upstream/banks` | 新增题库（可只传 `{"id": "yanxi"}`） |
| PUT | `/api/upstream/banks/<id>` | 修改题库 |
| DELETE | `/api/upstream/banks/<id>` | 删除题库 |
| POST | `/api/upstream/banks/order` | 重排查询顺序 `{"order": ["id1","id2"]}` |
| POST | `/api/upstream/preview` | 用**未保存**的配置试查一次 |
| POST | `/api/upstream/test` | 逐个测试外部题库连通性 |
| POST | `/api/questions/dedupe` | 查重 `{"dry_run": true}`，或合并 `{"keep": "newest\|oldest", "dry_run": false}` |
| GET | `/api/questions/<id>` | 取单条 |
| POST | `/api/questions` | 新增（按 question 去重 upsert） |
| PUT | `/api/questions/<id>` | 修改 |
| DELETE | `/api/questions/<id>` | 删除 |
| POST | `/api/questions/batch-delete` | 批量删除 `{"ids": [...]}` |
| POST | `/api/questions/clear` | 清空题库 `{"confirm": "DELETE_ALL"}` |
| POST | `/api/questions/<id>/reanswer` | 重新问 AI 覆盖答案 |
| POST | `/api/questions/normalize-types` | 中文题型批量转 OCS 词汇 `{"dry_run": true}` |
| GET | `/api/questions/export?format=json\|csv\|xlsx` | 导出（CSV 带 UTF-8 BOM，Excel 不乱码） |
| POST | `/api/questions/import` | 旧版 JSON 导入 `{"items": [...]}` |
| POST | `/api/questions/import/preview` | 上传 CSV/XLSX 解析预览（multipart，字段名 `file`） |
| POST | `/api/questions/import/commit` | 提交导入 `{"items", "source", "overwrite"}` |

导出 CSV 带 BOM，Excel 直接双击打开中文不会乱码；导出 Excel 走 `format=xlsx`。

### 导入接口说明

`/import/preview` 接收 multipart 上传，返回解析结果与建议的列映射：

```json
{
  "encoding": "gb18030", "delimiter": ",", "has_header": true,
  "headers": ["题目","答案","选项","题型"],
  "mapping": {"question": 0, "answer": 1, "options": 2, "type": 3},
  "rows": [{"line": 2, "question": "...", "answer": "...", "_status": "ok"}],
  "stats": {"ok": 10, "dup-in-file": 1, "missing-answer": 2}
}
```

想重新映射就带着 `mapping` 再请求一次；确认无误后把 `rows` 原样 POST 给
`/import/commit`。**服务端不保存上传内容**，所以容器重启不会丢状态，也不会堆积内存。

`overwrite=false` 时已存在的题目会被跳过（只新增不更新）。
`_status` 为 `missing-answer` 的行不会写入，但会在 `errors` 里带行号说明原因。

## 测试

```bash
# 单元测试（512 项：OCS 词汇 / 归一化 / 竞速 / 并发合并 / FTS / 限流 /
# 备份 / 后台任务 / 流式导出 …，全部离线）
python -m pytest tests/ -v

# 端到端接口测试（84 项断言，覆盖 OCS 对接/导入/图片识别/探测兼容）
python test_api.py --auto                        # 需要服务已启动
python test_api.py --auto --base http://192.168.1.100:5000 --token 你的token

# 自定义接口 / native_params 行为测试
python tools/mock_openai.py 5099 &               # 起一个假的 OpenAI 端点
python tools/test_custom_endpoint.py --mock-port 5099

# 交互模式
python test_api.py
```

`test_api.py --auto` 会写入探针数据并在结束时清理，可重复运行。

## 目录结构

```
├── main.py                       # 应用装配与启动信息
├── config.example.json           # 配置模板（复制为 config.json 后填写）
├── Dockerfile / docker-compose.yml
├── test_api.py                   # 端到端接口测试
├── api/
│   ├── common.py                 # 鉴权、响应封装、公开配置
│   ├── query.py                  # /api/query（对 OCS，无鉴权）
│   ├── questions.py              # 题库 CRUD 与导入导出（有鉴权）
│   └── config_api.py             # 配置、统计、OCS 对接（有鉴权）
├── utils/
│   ├── config.py                 # 配置加载 / 热更新 / endpoint 归一化
│   ├── db.py                     # 数据访问层（来源优先级、批量写入、流式导出）
│   ├── ocs.py                    # OCS 词汇层：题型、答案分隔符、答案对齐
│   ├── normalize.py              # 题干归一化与相似度
│   ├── bank_adapters.py          # 各家题库响应的适配（言溪等）
│   ├── upstream.py               # 外部题库兜底链路
│   ├── importer.py               # CSV / XLSX 解析、编码探测、列映射
│   └── aiAnwser.py               # AI 调用与答案解析
├── tests/                        # pytest 单元测试
│   ├── test_ocs.py               # OCS 词汇、答案对齐、配置生成
│   ├── test_normalize.py         # 题干归一化
│   ├── test_db_norm.py           # 归一化落库、来源优先级、查重
│   ├── test_answer_validity.py   # 答案有效性（拒答不能入库）
│   ├── test_importer.py          # CSV / XLSX 解析、分列选项、字母答案
│   ├── test_bank_adapters.py     # 题库响应适配
│   ├── test_upstream.py          # 外部题库兜底
│   └── test_pull_bank.py         # 拉题工具
├── webui/
│   ├── templates/index.html      # 管理台页面
│   └── static/
│       ├── css/                  # 6 个文件：base/layout/components/tables/dashboard/wizard
│       └── js/                   # 9 个文件：core + 各页面模块 + app 启动
└── tools/
    ├── mock_openai.py            # 本地 mock 端点，用于测试
    ├── test_custom_endpoint.py   # 接口兼容性测试
    ├── pull_bank.py              # 从其他题库批量拉题 / 导入 / 验证
    └── fix_answers.py            # 批量修复格式不合格的历史答案
```

前端用原生 JS/CSS，无构建步骤。JS 通过 `<script defer>` 顺序加载，各模块挂在
`window.OCS` 命名空间下；CSS 拆成 6 个文件按需加载。静态资源版本号按前端文件
mtime 自动计算（见 `utils/config.py` 的 `asset_version`），改完前端不用手工改版本号。

> **数据与配置不进版本库**：`config.json`（含密钥）、`question_bank.db`（题库数据）
> 均已在 `.gitignore` 中排除。首次启动会自动用 `config.example.json` 生成配置。

## 生产部署

### Docker（推荐）

不想自己构建可以直接拉多架构镜像（amd64 / arm64）：

```bash
docker run -d --name quizharbor -p 5000:5000   -v ./data:/data   -e OCS_ADMIN_TOKEN=你的token   ghcr.io/apertureprism/quizharbor:latest
```

```bash
git clone https://github.com/AperturePrism/QuizHarbor.git ocs-question-bank
cd ocs-question-bank
mkdir -p data
cp .env.example .env && vi .env        # 填 OCS_ADMIN_TOKEN 等敏感项
docker compose build
docker compose up -d
```

配置与数据库都在 `./data` 卷里，重建容器不丢数据。启动时 entrypoint 会把
`data/` 属主修正为容器内的 `ocs`(uid 1000)，宿主机目录属主不影响运行。

**`OCS_ADMIN_TOKEN` 等敏感项通过 `.env` 注入**（`docker-compose.yml` 里用
`${OCS_ADMIN_TOKEN:-}` 读取），优先级高于 `data/config.json`。
`.env` 已被 `.gitignore` 排除，不要把它提交上去。
改了环境变量后 `docker compose up -d` 重启生效。

> 若构建时报 `Network is unreachable`，说明 Docker daemon 走了代理而构建容器
> 拿不到出口。`docker-compose.yml` 里已配置 `build.network: host` 绕过。

常用运维命令：

```bash
docker compose logs -f              # 看日志
docker compose restart              # 重启
docker compose up -d --build        # 改代码后重建
docker compose down                 # 停止
```

### 不用 Docker

```bash
pip install -r requirements.txt waitress
OCS_ADMIN_TOKEN=你的token waitress-serve --call --host 0.0.0.0 --port 5000 main:create_app
```

> `--call` 必须加，否则 waitress 会把 `create_app` 当成 WSGI app 调用并报
> `create_app() takes 0 positional arguments but 2 were given`。

### systemd

```ini
[Unit]
Description=OCS Question Bank
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/ocs-question-bank
Environment=OCS_ADMIN_TOKEN=你的token
Environment=OCS_DATA_DIR=/var/lib/ocs-question-bank
ExecStart=/usr/local/bin/waitress-serve --call --host=0.0.0.0 --port=5000 main:create_app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

> SQLite 使用 WAL 模式，并发读没有问题；写操作已做 `busy_timeout` 与 upsert 处理。

## 致谢

原项目基于硅基流动 API 硬编码实现，本项目在其基础上重构为多接口可配置版本，
并新增 WebUI、三级兜底、题干归一化、答案对齐与来源优先级等能力。

## 许可证

[MIT](LICENSE)
