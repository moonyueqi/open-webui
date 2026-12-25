# tools_python

OpenWebUI 的 **单文件 Python Tool** 集中放在这里。

这种 tool 不是 HTTP 服务（区别于 `fengche/tool_server` 那类 OpenAPI 工具），而是
直接由 OpenWebUI 在 sandbox 里 import 并调用的 Python 文件——每个 `*.py` 文件
都需要定义一个 `class Tools` 并包含若干供模型调用的方法。

## 当前清单

| 文件 | 说明 | 测试 |
|---|---|---|
| `sz_weekly_weather_tool.py` | 调用苏州市气象局 `7DaysForecast` 接口，返回未来一周（白天/夜晚）结构化预报 | `tests/test_weekly_tool.py` |
| `rain_report_tool.py` | 按「降雨实况通报」红头模板生成服务材料，返回 Markdown 预览 + docx 下载链接 | `tests/test_rain_report_tool.py` |
| `ec_situation_tool.py` | 按预报时效取 EC 形势图（500hPa高度+850hPa风、850hPa湿度、3小时降水）与苏州单站时序图，交给视觉模型生成天气形势会商 | `tests/test_ec_situation_tool.py` |

### ec_situation_tool 数据约定

图片由上游出图程序写入宿主机 `/bigdata/EC`，容器内挂载为同名只读路径（见根目录
`docker-compose.yaml` 的 `EC_PICTURE_HOST_DIR`）。目录与命名：

```
/bigdata/EC/{YYYY}/{YYYYMMDD}/
    850wind_500gh_{YYYYMMDDHH}UTC_F{NN}.png   # 500hPa位势高度 + 850hPa风场
    850rh_{YYYYMMDDHH}UTC_F{NN}.png           # 850hPa相对湿度 + 风场
    tp3h_{YYYYMMDDHH}UTC_F{NN}.png            # 3小时降雨量（仅江苏范围）
    t_pre_3h_{YYYYMMDDHH}UTC.png              # 苏州单站 气温/气压 72小时时序
    10uv_by_3h_{YYYYMMDDHH}UTC.png            # 苏州单站 10米风速 72小时时序
```

起报时次为 UTC 00 / 12（北京时 08 时 / 20 时），时效 `F00`~`F72` 逐 3 小时，
每个时次共 77 张。工具会从最新时次往回找：若最新时次尚未出全图就自动回退上一时次
（时效相应变长），若目标时刻已超出 72 小时时效则直接报错。

## 安装 / 加载

OpenWebUI 管理员页 → Workspace → Tools → **Import**，上传对应的 `.py` 文件。

UI 里会按文件头部的 docstring（`title` / `author` / `version` / `description`）显示元数据。

## 跑测试

```bash
cd tools_python
python tests/test_weekly_tool.py
```

要求当前目录在 `sys.path` 里（`test_weekly_tool.py` 里 `from sz_weekly_weather_tool import Tools` 会从同级目录 import）。

```bash
cd sz_tools/tools_python
python tests/test_rain_report_tool.py
```

`test_rain_report_tool.py` 会在临时目录里造一批实况快照跑完整流程，不访问网络，
但需要 `templates/rain_report_template.docx` 已经生成（见下）。

## 降雨实况通报（rain_report_tool.py）

按苏州市气象局「降雨实况通报」红头模板出稿：实况取自地面站点 10 分钟快照，
天气预测取自苏州市气象台发布接口，产出一段 Markdown 预览和一个 docx 下载链接。

### 资源文件

`templates/` 下两个文件都要部署到宿主机的 `DOC_TEMPLATE_HOST_DIR`
（默认 `/root/opt/data/templates`），compose 会只读挂到容器内 `/app/backend/data/templates`：

| 文件 | 用途 |
|---|---|
| `rain_report_template.docx` | 红头模板 |
| `suzhou_districts.geojson` | 区县边界，用于把站点按经纬度打点到区县 |

工具不自己画红头，而是拿一份真实文稿当模板、只替换里面的文字和表格单元格，
这样字体、边框、红线全部原样保留。模板由范文生成：

```bash
cd sz_tools/tools_python
python scripts/make_rain_report_template.py tests/降雨实况通报.docx templates/rain_report_template.docx
```

生成出来的模板里，要填的位置都换成了 `{{KEY}}` 占位符
（`{{TITLE}}` / `{{OBS_BODY}}` / `{{NAT_SZ}}` / `{{MAXR_WJ}}` ……）。
换红头样式时，改好新的范文再跑一次这个脚本即可，工具代码不用动。

`suzhou_districts.geojson` 是从 `sz_tools/realtime_warning_push/data/districts.geojson`
复制来的，两边应保持同源。

### 站点归属区县：为什么必须打点

实况表自带「区县」列，但**不能用**——用真实样例
（`sz_tools/data_samples/raw/PROCESSED_202608060020.xlsx`，291 个苏州站）核实过两类问题：

- 市区的站大量填成泛化的「市辖区」（35 个），文本匹配会直接落选，苏州列基本空掉；
- 园区的站被成片标成「吴中区」（24 个，含范文用到的"苏州工业园区钱家田"），
  文本匹配会把它们错算进吴中列。

改成按经纬度打点后，这 59 个站全部归位，291 个站 0 个无法归属。

打点带了「容差 0.05° 内取最近区县」的兜底，用来盖住市界与区县边界之间的细微缝隙。
副作用是长江在张家港段还不到 5km 宽，江北的靖江站会被吸成张家港的站，
所以 `collect_obs` 里**先用「城市」列圈定苏州、再用打点确定具体区县**——
城市列是可靠的，不可靠的只是区县列。

### 数据口径

| 项 | 口径 |
|---|---|
| 统计时段 | 预报员在聊天里说（"25日17时到26日15时"、"最近12小时"），按整点对齐；不说则默认最近 24 小时 |
| 累计雨量 | 时段内每个整点快照的「小时降水量」列累加——该列本身就是过去 1 小时累计，22 小时的时段只读 22 份文件（实测 8 秒左右出稿） |
| 实况缺文件 | 只要有一个整点的快照缺失或读不出来就**不出稿**，返回一句"某某时次的实况文件暂时缺失，请稍后再试"。缺一个整点就少算一小时降水，雨量会偏小，这种稿子不能用。路径、模板等排查信息只写容器日志，不进聊天 |
| 最大小时雨强 | 整点小时口径（不是滑动小时） |
| 最大阵风 | 各整点快照「最大瞬时风速」的最大值，按蒲福风级换算。表里另有「最大阵风风速」「最大风速」两列，前者样例中常小于 10 分钟平均风的最大值、语义存疑，后者是平均风口径，都不用 |
| 表格 8 列 | 苏州(58349)、常熟(58352)、张家港(58353)、昆山(58356)、吴江(58359)、太仓(58377)、吴中/东山(58358)、相城(58349)；苏州列的最大雨量/雨强按姑苏 + 高新区 + 园区三区合并统计 |
| 正文区县 | 细粒度（姑苏、园区、新区分开写），与表格的合并口径不同 |
| 雨情描述 | 覆盖面按有降水站占比分三档（大部分/部分/少数地区），量级取有降水站 P25~P75 的区间，"局部达"取最高量级及其集中的区县 |
| 降水量级标准 | 国标 GB/T 28592 只有 12 小时和 24 小时两套阈值，按统计时段长度二选一：**不超过 12 小时用 12 小时标准，超过则用 24 小时标准**。不换的话短时段会明显说轻——5 小时下 20 毫米按 24 小时标准只算"中雨"，实际已到大雨量级。换的是阈值常量，不需要额外读数据。用 12 小时标准时会在回复里说明一句，免得同样的雨量换个时段问出来量级不同、让人以为算错了 |
| 站名 | 国家站用惯用简称（58377 原始站名是"太仓国家气象观测站"，显示为"太仓"）；区域站剥掉自带的地名前缀（"苏州工业园区钱家田" → "钱家田"），否则会拼出"吴江区吴江屯村站"这种重复 |

苏州国家站（58349）站址在相城，所以表格里「苏州」和「相城」两列的国家站雨量本来就相同。

### 依赖

`python-docx`、`pandas`、`openpyxl`、`shapely`、`requests` —— 都已经在
`backend/requirements.txt` 里，OpenWebUI 镜像自带，不需要额外装。

### 已知开放项

- **站网范围**：实况快照里只有 291 个苏州站，是气象部门的站网。范文里的代表站
  （"锦丰镇同兴圩""周庄镇龙亭村""浮桥镇向阳水闸"）不在其中，应该来自水利部门站网，
  所以本工具算出的极值站可能和人工稿对不上。是否要接入含水利站的数据源待定。
- 站网里的高速公路交通站（"沪蓉下行K1135应用（交通）"这类）**照常参与**极值统计，
  已确认不做过滤。
