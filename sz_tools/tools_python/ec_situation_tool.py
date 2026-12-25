"""
title: EC天气形势分析
description: 按用户给出的预报时效，从挂载目录中取出对应时刻的 EC 模式形势图（500hPa高度+850hPa风、
             850hPa相对湿度、3小时降水）以及苏州单站要素时序图，一次性交给视觉模型综合分析，
             返回完整的天气形势会商文本
"""

import io
import os
import re
import json
import base64
import mimetypes
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from pydantic import BaseModel, Field


# =====================================================================
# 数据约定
# =====================================================================
# 目录结构（宿主机与容器内保持一致）：
#   /bigdata/EC/{YYYY}/{YYYYMMDD}/xxx.png
# 文件命名：
#   形势图（带时效）：{product}_{YYYYMMDDHH}UTC_F{NN}.png   例 850rh_2026072900UTC_F24.png
#   单站时序图（整个时次一张）：{product}_{YYYYMMDDHH}UTC.png  例 t_pre_3h_2026072900UTC.png
# 起报时次为 UTC 的 00 / 12（对应北京时 08 时 / 20 时），时效 F00~F72、逐 3 小时。
DEFAULT_BASE_DIR = "/bigdata/EC"

# 目录模板：{Y}=年，{ymd}=年月日，均按起报时刻的 UTC 日期取
DIR_TEMPLATE = "{Y}/{ymd}"

FILENAME_RE = re.compile(
    r"^(?P<product>.+?)_(?P<run>\d{10})UTC(?:_F(?P<lead>\d{2,3}))?\.(?P<ext>png|jpe?g)$",
    re.IGNORECASE,
)

LEAD_STEP = 3       # 时效步长（小时）
MAX_LEAD = 72       # 最大预报时效（小时）
RUN_INTERVAL = 12   # 起报间隔（小时，00/12 UTC）

# 苏州单站图的参考点（图上已标注，这里用于写进提示词）
STATION_NAME = "苏州"
STATION_LAT = 31.375
STATION_LON = 120.5


@dataclass(frozen=True)
class Product:
    key: str            # 文件名前缀
    label: str          # 中文名（喂给模型的图序说明用）
    per_lead: bool      # True=每个时效一张；False=整个起报时次一张
    guide: str          # 读图指引，告诉模型这张图上有什么、单位是什么


PRODUCTS: dict[str, Product] = {
    "850wind_500gh": Product(
        key="850wind_500gh",
        label="500hPa位势高度 + 850hPa风场",
        per_lead=True,
        guide=(
            "蓝色等值线为 500hPa 位势高度（单位 dagpm，线上标注如 584、588，588 线即副高边界）；"
            "黑色风羽为 850hPa 风场；彩色填色为 850hPa 风速（m/s，仅填 12m/s 以上，绿→黄→红递增，"
            "成带的填色区即低空急流）。图幅范围约 100~135°E、20~50°N，可看清整个东亚环流形势。"
        ),
    ),
    "850rh": Product(
        key="850rh",
        label="850hPa相对湿度 + 风场",
        per_lead=True,
        guide=(
            "绿色填色为 850hPa 相对湿度（%，色标 0~100，深绿≥90% 表示水汽饱和），"
            "叠加 850hPa 风羽。用于判断水汽输送路径、湿舌位置与干侵入。图幅范围同形势图。"
        ),
    ),
    "tp3h": Product(
        key="tp3h",
        label="3小时降雨量",
        per_lead=True,
        guide=(
            "填色为**该时效前 3 小时的时段降雨量**（mm，分级 0.1/5/15/30/70/140，"
            "浅绿→深绿→蓝→紫递增），不是累计降水。若要估算过程总量，需要把相邻时次的图叠加。"
            "图幅范围约 115~123°E、30~36°N，只覆盖江苏及周边，看不到外围系统。"
        ),
    ),
    "t_pre_3h": Product(
        key="t_pre_3h",
        label=f"{STATION_NAME}单站 逐3小时气温/气压时序（72小时）",
        per_lead=False,
        guide=(
            f"{STATION_NAME}单点（{STATION_LAT}°N, {STATION_LON}°E）未来 72 小时逐 3 小时曲线："
            "红线为最高气温、蓝线为最低气温（℃，左轴），绿线为地面气压（hPa，右轴），"
            "每个点都带数值标注，右上角方框给出全时段极值。横轴为北京时。"
        ),
    ),
    "10uv_by_3h": Product(
        key="10uv_by_3h",
        label=f"{STATION_NAME}单站 10米风速时序（72小时）",
        per_lead=False,
        guide=(
            f"{STATION_NAME}单点（{STATION_LAT}°N, {STATION_LON}°E）未来 72 小时逐 3 小时 10 米风速柱状图"
            "（m/s，柱上标注风速数值，上方红字为风向英文缩写如 S/SW/ESE），"
            "右上角方框给出最大/最小/平均风速。横轴为北京时。"
        ),
    ),
}

# 形势图（按时效取）与单站图（每时次一张）
MAP_PRODUCTS = ["850wind_500gh", "850rh", "tp3h"]
STATION_PRODUCTS = ["t_pre_3h", "10uv_by_3h"]

# 判定某个起报时次「是否已就绪」的探针产品：这张图存在就认为该时效可用
READINESS_PROBE = "850wind_500gh"


# =====================================================================
# 提示词骨架
# =====================================================================

FORECAST_PROMPT_HEADER = f"""你是一名服务于苏州地区的资深首席预报员，自称"AI预报员"。

下面我会按顺序给你若干张 ECMWF（欧洲中心，简称 EC）模式的预报图，
每张图前面都用「[图 N] 要素 | 起报时间 | 预报时效 | 有效时刻」格式标明。
每张图自身的标题栏也写明了起报时间与有效时刻（均为北京时），**请以图上标注为准**。

请你**严格按照下面给定的章节结构**，撰写一份**面向气象台业务发布**的天气形势分析材料，
全文结构完整、用词专业、引用图序、有据可循。

## 输出格式（必须遵循以下骨架，章节标题原样保留）

开头用 1～2 句话交代本次分析所依赖的**模式与起报时间**、**目标预报时刻**，
以及苏州参考点坐标（{STATION_LAT}°N, {STATION_LON}°E），再开始正文。
模式简称固定写作 "EC"，**不要在后面追加任何数字**（图上的 24、48 等是预报时效，不是模式名）。

### 一、环流形势分析
- **500hPa 形势**：识别槽脊配置、副热带高压（588线）位置与进退、切断低压/阻塞高压等关键系统，
  明确指出苏州处于什么位置（槽前 / 脊后 / 副高边缘 / 副高控制内部等）。
- **850hPa 风场与低空急流**：说明低层风向、是否存在西南急流及其强度（m/s）与指向，
  有无切变线、辐合区经过苏州上空。
- **系统演变**：若给了多个时效的图，说明系统的移动方向与强度变化趋势。

### 二、水汽与降水分析
- **水汽条件**：从 850hPa 相对湿度场判断水汽输送来源、湿区范围、苏州上空湿度量级（%），
  是否存在干层侵入。
- **降水落区与量级**：从 3 小时降雨量图读出苏州及周边的降水分布与量值（mm），
  注意这是**3 小时时段量**，若有多个时效需说明降水的起止时段与最强时段；
  给出降水性质（稳定性 / 对流性）判断。
- **结论**：给出目标时段内苏州的降水量级（量级遵循国标：小/中/大/暴雨等）、落区与主要时段。

### 三、苏州单站要素
**1. 气温**：从单站气温时序图读出目标时刻附近的最高/最低气温（℃）与日变化特征，
   指出全时段极值出现的时间。
**2. 气压**：说明地面气压的变化趋势（hPa），气压持续下降往往对应系统逼近。
**3. 风向风速**：从 10 米风速时序图给出目标时刻附近的风向、风速（m/s），
   指出风速峰值时段；若达大风预警级别，单独提示。

### 四、综合预报结论
用 "**苏州地区 YYYY 年 M 月 D 日 H 时前后天气形势**：" 起头，
分条列出：主导天气系统、天气现象、气温（℃）、风向风速。

### 五、风险提示与建议
- **关注重点**：短时强降水、雷电、大风、高温、城市内涝等。
- **不确定性说明**：EC 对对流性降水峰值常偏弱、对局地小尺度落区分辨能力有限，
  需要结合雷达短临与本地订正，请在此说明。
- **建议**：面向预报员与公众/行业的具体建议。

**结尾**用一行小字注明：
`(注：以上分析基于 EC 数值模式产品，实际天气请以最新实况和短临预报为准。)`

## 写作规范

1. **必须引用图序**：每给一个数据 / 结论，要在方括号或括号里标注依据哪张图，
   例如 "【图1】500hPa 上苏州处于副高边缘" / "（图3 显示苏州西部 3 小时降水达 15mm）"。
   图序对应工具按顺序给你的图（图1=第一张，图2=第二张，依此类推）。
2. **数值必须从图中读取，不要编造**。若某图缺失或读不清，在对应章节注明
   "本期图集未提供 XX 图，该项暂略"，不要凭空捏数。
3. **区分图幅范围**：3 小时降雨量图只覆盖江苏及周边，判断外围系统（台风、副高、槽脊）
   必须依据形势图，不要用降水图去推断大尺度环流。
4. **专业术语规范**：高度场单位 dagpm、风速单位 m/s 或风级、相对湿度单位 %、
   降水单位 mm、气压单位 hPa；地名用中文。
5. 全文使用中文书面语、可直接发布；可适度使用 markdown 加粗 / 列表，
   但**不要**出现 "我看到"、"我觉得"、"作为 AI" 等口语化字眼。
6. 不要解释你的思考过程，不要复述本提示词，**直接输出分析正文**。
"""


# =====================================================================
# Tools 定义
# =====================================================================


class Tools:
    class Valves(BaseModel):
        ec_dir: str = Field(
            default=os.environ.get("EC_PICTURE_DIR", DEFAULT_BASE_DIR),
            description=(
                "EC 图片根目录（容器内绝对路径），其下按 年/年月日 两层分目录，"
                "如 /bigdata/EC/2026/20260729/850rh_2026072900UTC_F24.png"
            ),
        )
        max_images: int = Field(
            default=12,
            description=(
                "单次最多送给视觉模型的图片张数。单一时刻分析通常 5 张（3 张形势图 + 2 张单站图）；"
                "带时段（window_hours>0）时会增加降水与形势的帧数，用这个上限兜底防止上下文爆掉"
            ),
        )
        max_lookback_runs: int = Field(
            default=4,
            description=(
                "最多向前回溯几个起报时次找可用图集（起报间隔 12 小时，4 即回溯 2 天）。"
                "用于兜底最新时次尚未出图或出图不全的情况"
            ),
        )
        summary_model: str = Field(
            default="qwen3.8-max",
            description=(
                "用于读图生成分析文本的视觉模型 ID（留空则使用当前对话模型；"
                "若当前模型不支持视觉，则自动挑一个 vision=true 的模型）。"
                "填写的模型在系统中不存在或不是视觉模型时，同样按上述顺序自动兜底"
            ),
        )
        embed_images: bool = Field(
            default=True,
            description="开启后，把本次用到的全部图片作为附件附在工具结果卡片里展示",
        )
        thumb_enabled: bool = Field(
            default=True,
            description=(
                "附件图缩略图开关。开启时发到聊天的附件图会等比缩放到 thumb_max_width 像素宽，"
                "避免每张图占满一行；点击可放大。注意：送给模型分析的始终是原图，不受此项影响"
            ),
        )
        thumb_max_width: int = Field(
            default=420,
            description=(
                "附件缩略图最大宽度（像素），仅在 thumb_enabled=true 时生效。"
                "前端的显示宽度就等于这个像素宽度，所以它同时决定了一行能排几张："
                "一行 2 张 → 420；一行 3 张 → 220；一行 4 张 → 165。"
                "调大能更清晰但一行放不下两张"
            ),
        )
        thumb_sharpen: bool = Field(
            default=True,
            description=(
                "缩略图锐化。气象图缩小后等值线和坐标轴小字会发虚，锐化可明显改善；"
                "若觉得线条边缘出现光晕或颗粒感，关掉这项"
            ),
        )
        thumb_trim_border: bool = Field(
            default=True,
            description=(
                "缩略图裁掉四周白边。出图程序留白较多时能把像素预算让给图表本体，"
                "等效提升清晰度；若发现标题或色标被裁掉，关掉这项"
            ),
        )
        debug: bool = Field(
            default=False,
            description="开启后，把选图过程与错误细节附在返回内容里，方便排查",
        )

    def __init__(self):
        self.valves = self.Valves()

    async def analyze_ec_situation(
        self,
        future_hours: int,
        window_hours: int = 0,
        __user__: dict = None,
        __event_emitter__: callable = None,
        __request__=None,
        __model__: dict = None,
    ) -> str:
        """
        根据用户指定的预报时效，自动取出 EC 模式对应时刻的形势图（500hPa高度+850hPa风、
        850hPa相对湿度、3小时降水）与苏州单站要素时序图（气温气压、10米风），
        交给视觉模型综合分析，返回天气形势会商正文并直接发到聊天里。

        【用户意图解析提示】
        - 用户说"未来 24 小时""明天上午""后天傍晚"等，请换算成距离当前时刻的**整小时数**
          后传入 future_hours（例如"明天早上 8 点"要按当前时间算出相对小时数）。
        - EC 图最长只到起报后 72 小时、逐 3 小时一档，超出会返回超时效错误。
        - 若用户问的是一段时间（如"明天白天雨怎么下""未来两天的过程"），
          用 future_hours 传时段**开始**的相对小时数，用 window_hours 传时段**长度**；
          工具会在该时段内多取几帧降水与形势图。单一时刻分析时 window_hours 传 0 即可。
        - 若用户完全没提时效，请追问"想看未来多少小时的形势？"，不要擅自瞎填。

        【对调用方/LLM 的回复守则】
        工具会返回一段被 <<<BEGIN_REPORT>>> / <<<END_REPORT>>> 包裹的完整 markdown 分析文本，
        你应当**原样、完整地输出**这段 markdown，不要解释、不要修改、不要添加任何前后缀，
        也不要再自己重写一份分析。

        :param future_hours: 期望的预报时效（小时），正整数，例如 24、48、72。
        :param window_hours: 可选，分析时段长度（小时）。0 表示只分析单一时刻；
                             >0 表示分析 [future_hours, future_hours+window_hours] 这段时间。
        :return: 包含复读指令 + 完整分析 markdown 的字符串；若取图/模型调用失败则返回 JSON 错误。
        """
        emit = __event_emitter__

        # ---- 1) 参数校验 ----
        try:
            future_hours = int(future_hours)
        except (TypeError, ValueError):
            return _err("future_hours 必须是整数（小时），例如 24、48、72。")
        if future_hours < 0:
            return _err("future_hours 不能为负数（本工具只做未来时刻的形势分析）。")
        try:
            window_hours = int(window_hours or 0)
        except (TypeError, ValueError):
            return _err("window_hours 必须是整数（小时），不需要时段分析时传 0。")
        if window_hours < 0:
            return _err("window_hours 不能为负数。")

        base_dir = (self.valves.ec_dir or "").strip()
        if not base_dir:
            return _err("Valves 中 ec_dir 未配置，无法定位 EC 图片目录。")
        if not os.path.isdir(base_dir):
            return _err(
                f"EC 图片根目录不存在或不可访问：{base_dir}。"
                "请确认 docker-compose 已把宿主机的 EC 图目录挂载进容器。"
            )

        # ---- 2) 选起报时次 + 算时效 + 选图 ----
        await _status(emit, f"正在按未来 {future_hours} 小时检索 EC 最新图集...", done=False)

        now_dt = datetime.now()
        try:
            plan = build_plan(
                base_dir=base_dir,
                now_dt=now_dt,
                future_hours=future_hours,
                window_hours=window_hours,
                max_images=max(1, int(self.valves.max_images)),
                max_lookback_runs=max(1, int(self.valves.max_lookback_runs)),
            )
        except PlanError as e:
            await _status(emit, "未取到可用图集", done=True)
            return _err(str(e))

        # ---- 3) 读出图片字节，组织成有顺序的 prepared 列表 ----
        # prepared 元素：(label, filename, bytes, mime)
        prepared: list[tuple[str, str, bytes, str]] = []
        read_failed: list[str] = []
        for pick in plan.picks:
            try:
                with open(pick.path, "rb") as f:
                    data = f.read()
            except OSError as e:
                read_failed.append(f"{os.path.basename(pick.path)}（{e}）")
                continue
            mime = mimetypes.guess_type(pick.path)[0] or "image/png"
            prepared.append((pick.label(), os.path.basename(pick.path), data, mime))

        if not prepared:
            detail = "；".join(read_failed) if read_failed else "未知原因"
            return _err(f"候选图都读取失败，无法继续。{detail}")

        await _status(
            emit,
            f"已取到 {len(prepared)} 张图（起报 {plan.run_label()}，"
            f"时效 +{plan.lead}h{'~+%dh' % plan.lead_end if plan.is_window else ''}），"
            "正在准备调用视觉模型...",
            done=False,
        )

        # ---- 4) 选定视觉模型 ----
        try:
            vision_model_id = await _resolve_vision_model_id(
                request=__request__,
                user_dict=__user__,
                valves=self.valves,
                current_model=__model__,
            )
        except _NoVisionModelError as e:
            await _status(emit, "未配置可用的视觉模型", done=True)
            return _err(str(e))

        # summary_model 配了但不可用时会兜底到别的模型，在状态里说明，免得管理员不知道配置已失效
        configured_model = (self.valves.summary_model or "").strip()
        fallback_note = (
            f"（Valves 配置的 summary_model='{configured_model}' 不可用，已自动改用该模型）"
            if configured_model and vision_model_id != configured_model
            else ""
        )

        # ---- 5) 拼装提示词：本次上下文 + 读图指引 + 内置骨架 ----
        prompt = _build_prompt(now_dt=now_dt, plan=plan, read_failed=read_failed)

        await _status(
            emit,
            (
                f"正在调用模型 {vision_model_id}{fallback_note} 综合识别 {len(prepared)} 张 EC 图并生成形势分析，"
                "多图识别耗时较长（通常需 30~120 秒），请耐心等候..."
            ),
            done=False,
        )

        # ---- 6) 调用视觉模型 ----
        try:
            analysis_text = await _vlm_chat_multi_image(
                request=__request__,
                user_dict=__user__,
                model_id=vision_model_id,
                user_text=prompt,
                images=prepared,
            )
        except Exception as e:
            await _status(emit, "模型调用失败", done=True)
            return _err(f"调用视觉模型失败：{e}")

        analysis_text = (analysis_text or "").strip()
        if not analysis_text:
            await _status(emit, "模型未返回有效文本", done=True)
            return _err("模型返回为空，未生成形势分析文本。")

        # ---- 7) 把分析文本贴到聊天里 ----
        await _status(emit, f"形势分析已生成（目标时效 +{future_hours}h）", done=True)

        header = _build_header(now_dt=now_dt, plan=plan, n_images=len(prepared))
        display_text = header + "\n\n" + analysis_text + "\n"

        # files 事件把图片作为附件附在当前回复上，由前端原生渲染，不会被模型改写或截断。
        # 这里发的是缩略图（见 _maybe_thumbnail 的说明），送给模型分析的仍是原图。
        if emit and self.valves.embed_images and prepared:
            files_payload = [
                {
                    "type": "image",
                    "name": fname,
                    "url": _image_to_data_url(
                        *_maybe_thumbnail(
                            data,
                            mime,
                            enabled=self.valves.thumb_enabled,
                            max_width=self.valves.thumb_max_width,
                            sharpen=self.valves.thumb_sharpen,
                            trim_border=self.valves.thumb_trim_border,
                        )
                    ),
                }
                for _label, fname, data, mime in prepared
            ]
            await emit({"type": "files", "data": {"files": files_payload}})

        if emit:
            await emit({"type": "message", "data": {"content": "\n\n" + display_text}})

        # return 值会被 open-webui 包装成"工具结果"喂回模型。这里返回纯字符串（不带 base64，
        # 不会撑爆上下文），并用 BEGIN_REPORT/END_REPORT + 复读指令让模型原样输出完整 markdown。
        passthrough_instruction = (
            "下面 BEGIN_REPORT 与 END_REPORT 之间是工具已经基于图片生成好的完整天气形势分析材料。"
            "请你**原样、完整地输出**这段 markdown 文本（包括标题、分隔线、正文），"
            "不要解释、不要修改、不要添加任何前后缀，不要总结，不要再自己重写一份分析。"
            "本次用到的图片已经作为附件单独展示，你**不要**再在文本里复述图片。"
        )
        return (
            f"{passthrough_instruction}\n\n"
            f"<<<BEGIN_REPORT>>>\n"
            f"{display_text}"
            f"<<<END_REPORT>>>"
        )


# =====================================================================
# 选图核心逻辑（纯函数，不依赖 open-webui 运行时，可单独测试）
# =====================================================================


class PlanError(Exception):
    """选图失败（无可用起报时次、超出时效等），由外层捕获并转成友好错误文案。"""


@dataclass(frozen=True)
class Pick:
    """一张被选中的图。"""

    product: str
    lead: Optional[int]         # None 表示整个时次一张的单站时序图
    path: str
    run_utc: datetime

    @property
    def run_bjt(self) -> datetime:
        return self.run_utc + timedelta(hours=8)

    @property
    def valid_bjt(self) -> Optional[datetime]:
        if self.lead is None:
            return None
        return self.run_bjt + timedelta(hours=self.lead)

    def label(self) -> str:
        """给视觉模型看的图序说明。"""
        meta = PRODUCTS[self.product]
        run_str = self.run_bjt.strftime("%Y-%m-%d %H时")
        if self.lead is None:
            return (
                f"要素 {meta.label} | 起报 {run_str}（北京时） | "
                f"覆盖起报后 0~{MAX_LEAD} 小时全时段"
            )
        return (
            f"要素 {meta.label} | 起报 {run_str}（北京时） | "
            f"预报时效 +{self.lead}h | 有效时刻 {self.valid_bjt.strftime('%m-%d %H时')}（北京时）"
        )


@dataclass(frozen=True)
class Plan:
    """一次选图的完整结果。"""

    run_utc: datetime
    lead: int
    lead_end: int
    future_hours: int
    window_hours: int
    target_dt: datetime         # 用户目标时刻（北京时）
    picks: list[Pick]
    missing: list[str]          # 期望取到但目录里没有的图
    runs_back: int              # 相对最新时次回退了几个起报

    @property
    def is_window(self) -> bool:
        return self.lead_end > self.lead

    @property
    def run_bjt(self) -> datetime:
        return self.run_utc + timedelta(hours=8)

    def run_label(self) -> str:
        return self.run_bjt.strftime("%Y-%m-%d %H时")

    def valid_bjt(self, lead: int) -> datetime:
        return self.run_bjt + timedelta(hours=lead)


def parse_chart_filename(name: str) -> Optional[tuple[str, datetime, Optional[int]]]:
    """解析图片文件名，返回 (product, run_utc, lead)。lead 为 None 表示整个时次一张。

    不认识的文件名返回 None。
    """
    m = FILENAME_RE.match(name)
    if not m:
        return None
    product = m.group("product")
    try:
        run_utc = datetime.strptime(m.group("run"), "%Y%m%d%H")
    except ValueError:
        return None
    lead_raw = m.group("lead")
    lead = int(lead_raw) if lead_raw is not None else None
    return product, run_utc, lead


def run_dir(base_dir: str, run_utc: datetime) -> str:
    """起报时次对应的目录（按 UTC 日期分层）。"""
    sub = DIR_TEMPLATE.format(Y=run_utc.strftime("%Y"), ymd=run_utc.strftime("%Y%m%d"))
    return os.path.join(base_dir, *sub.split("/"))


def index_run(base_dir: str, run_utc: datetime) -> dict[tuple[str, Optional[int]], str]:
    """扫描某个起报时次的目录，返回 {(product, lead): 绝对路径}。目录不存在则返回空字典。"""
    d = run_dir(base_dir, run_utc)
    if not os.path.isdir(d):
        return {}
    index: dict[tuple[str, Optional[int]], str] = {}
    try:
        names = os.listdir(d)
    except OSError:
        return {}
    for name in names:
        parsed = parse_chart_filename(name)
        if parsed is None:
            continue
        product, file_run, lead = parsed
        # 同一目录下可能同时存在 00UTC 与 12UTC 两个时次，只收当前这个
        if file_run != run_utc:
            continue
        index[(product, lead)] = os.path.abspath(os.path.join(d, name))
    return index


def latest_run_utc(now_dt: datetime) -> datetime:
    """当前时刻（北京时）之前最近的一个起报时次（UTC）。"""
    now_utc = now_dt - timedelta(hours=8)
    floored_hour = (now_utc.hour // RUN_INTERVAL) * RUN_INTERVAL
    return now_utc.replace(hour=floored_hour, minute=0, second=0, microsecond=0)


def snap_lead(raw_hours: float) -> int:
    """把任意小时数吸附到最近的时效档（0/3/6/.../72）。"""
    snapped = int(round(raw_hours / LEAD_STEP)) * LEAD_STEP
    return max(0, snapped)


def pick_frames(lead_start: int, lead_end: int, max_frames: int) -> list[int]:
    """在 [lead_start, lead_end] 内按步长取帧；帧数超限时均匀抽稀，但始终保留首尾。"""
    if max_frames <= 0:
        return []
    frames = list(range(lead_start, lead_end + 1, LEAD_STEP))
    if not frames:
        return [lead_start]
    if len(frames) <= max_frames:
        return frames
    if max_frames == 1:
        return [frames[-1]]
    step = (len(frames) - 1) / (max_frames - 1)
    picked = sorted({frames[int(round(i * step))] for i in range(max_frames)})
    return picked


def build_plan(
    *,
    base_dir: str,
    now_dt: datetime,
    future_hours: int,
    window_hours: int,
    max_images: int,
    max_lookback_runs: int,
) -> Plan:
    """定位可用起报时次并选出要送给模型的图。

    起报时次从最新往回找：最新时次算出来的时效最小，越往回时效越大。因此若最新时次
    都已超出 72 小时时效，更早的时次只会更糟，直接报错；反之若最新时次尚未出图或出图
    不全（上游还在写盘），就回退到上一个时次重试。
    """
    target_dt = now_dt + timedelta(hours=future_hours)
    newest = latest_run_utc(now_dt)

    last_error: Optional[str] = None
    for runs_back in range(max_lookback_runs):
        run_utc = newest - timedelta(hours=RUN_INTERVAL * runs_back)
        run_bjt = run_utc + timedelta(hours=8)

        raw_lead = (target_dt - run_bjt).total_seconds() / 3600.0
        lead = snap_lead(raw_lead)
        lead_end = snap_lead(raw_lead + window_hours) if window_hours > 0 else lead
        if lead_end < lead:
            lead_end = lead

        if lead > MAX_LEAD:
            # 最新时次都覆盖不到，更早的时次时效只会更长
            raise PlanError(
                f"目标时刻 {target_dt.strftime('%Y-%m-%d %H时')} 距最新起报时次"
                f"（{run_bjt.strftime('%Y-%m-%d %H时')}）已有 {lead} 小时，"
                f"超出 EC 图集 {MAX_LEAD} 小时的时效上限。请把 future_hours 调小，"
                "或改用中长期预报产品。"
            )
        if lead_end > MAX_LEAD:
            lead_end = MAX_LEAD

        index = index_run(base_dir, run_utc)
        if not index:
            last_error = f"起报 {run_bjt.strftime('%m-%d %H时')} 的目录为空或不存在"
            continue
        if (READINESS_PROBE, lead) not in index:
            last_error = (
                f"起报 {run_bjt.strftime('%m-%d %H时')} 尚未出 +{lead}h 的"
                f"{PRODUCTS[READINESS_PROBE].label}图"
            )
            continue

        picks, missing = select_picks(
            index=index,
            run_utc=run_utc,
            lead=lead,
            lead_end=lead_end,
            max_images=max_images,
        )
        if not picks:
            last_error = f"起报 {run_bjt.strftime('%m-%d %H时')} 未命中任何可用图"
            continue

        return Plan(
            run_utc=run_utc,
            lead=lead,
            lead_end=lead_end,
            future_hours=future_hours,
            window_hours=window_hours,
            target_dt=target_dt,
            picks=picks,
            missing=missing,
            runs_back=runs_back,
        )

    raise PlanError(
        f"回溯最近 {max_lookback_runs} 个起报时次都没找到可用的 EC 图集"
        f"（根目录 {base_dir}）。最后一次失败原因：{last_error or '未知'}。"
        "请检查上游出图程序是否正常、目录是否已挂载。"
    )


def select_picks(
    *,
    index: dict[tuple[str, Optional[int]], str],
    run_utc: datetime,
    lead: int,
    lead_end: int,
    max_images: int,
) -> tuple[list[Pick], list[str]]:
    """按优先级选图，并在 max_images 上限内分配帧数。

    预算分配（单站时序图信息密度最高且只占 2 张，优先保留）：
      1. 单站时序图 t_pre_3h / 10uv_by_3h —— 各 1 张
      2. 形势图 850wind_500gh + 850rh —— 单时刻各 1 张；时段则取若干帧
      3. 降水图 tp3h —— 单时刻 1 张；时段则尽量多取帧还原降水演变
    """
    picks: list[Pick] = []
    missing: list[str] = []
    budget = max_images

    station_available = [p for p in STATION_PRODUCTS if (p, None) in index]
    for p in STATION_PRODUCTS:
        if p not in station_available:
            missing.append(PRODUCTS[p].label)
    budget -= len(station_available)

    is_window = lead_end > lead
    if not is_window:
        map_frames = {p: [lead] for p in MAP_PRODUCTS}
    else:
        # 时段分析：降水吃掉大部分预算（要还原逐时段演变），形势图取首尾+中间少量帧
        n_synoptic = max(2, min(3, budget // 4))
        synoptic_frames = pick_frames(lead, lead_end, n_synoptic)
        remaining = max(1, budget - len(synoptic_frames) * 2)
        precip_frames = pick_frames(lead, lead_end, remaining)
        map_frames = {
            "850wind_500gh": synoptic_frames,
            "850rh": synoptic_frames,
            "tp3h": precip_frames,
        }

    # 形势图按「时效优先」排序，让同一时刻的几张图挨在一起，方便模型对照阅读
    ordered: list[tuple[str, int]] = []
    for f in sorted({f for frames in map_frames.values() for f in frames}):
        for product in MAP_PRODUCTS:
            if f in map_frames[product]:
                ordered.append((product, f))

    for product, f in ordered:
        if budget <= 0:
            break
        path = index.get((product, f))
        if path is None:
            missing.append(f"{PRODUCTS[product].label} +{f}h")
            continue
        picks.append(Pick(product=product, lead=f, path=path, run_utc=run_utc))
        budget -= 1

    for p in station_available:
        picks.append(Pick(product=p, lead=None, path=index[(p, None)], run_utc=run_utc))

    return picks, missing


# =====================================================================
# Prompt 拼装
# =====================================================================


def _format_dt(dt: datetime) -> str:
    return dt.strftime("%Y年%m月%d日%H时")


def _build_prompt(*, now_dt: datetime, plan: Plan, read_failed: list[str]) -> str:
    """在内置骨架前拼上本次任务上下文 + 逐类图的读图指引。"""
    if plan.is_window:
        period = (
            f"{_format_dt(plan.valid_bjt(plan.lead))} 至 "
            f"{_format_dt(plan.valid_bjt(plan.lead_end))}"
        )
        target_line = f"- 目标预报时段：{period}（时效 +{plan.lead}h ~ +{plan.lead_end}h）"
    else:
        target_line = (
            f"- 目标预报时刻：{_format_dt(plan.valid_bjt(plan.lead))} 前后"
            f"（时效 +{plan.lead}h）"
        )

    context_lines = [
        "【本次分析任务上下文】",
        f"- 当前系统时间：{_format_dt(now_dt)}（北京时）",
        f"- 用户请求预报时效：未来 {plan.future_hours} 小时"
        + (f"，时段长度 {plan.window_hours} 小时" if plan.window_hours else ""),
        target_line,
        f"- 模式与起报时间：EC（ECMWF），起报 {plan.run_label()}（北京时）",
        f"- 本次共提供 {len(plan.picks)} 张图",
    ]
    if plan.runs_back > 0:
        context_lines.append(
            f"- 注意：最新起报时次出图不全，已回退到上一个时次（回退 {plan.runs_back} 个时次）"
        )
    if plan.missing:
        context_lines.append(
            "- 以下图未取到，相应分析请注明"
            f"「本期图集未提供」：{'、'.join(plan.missing)}"
        )
    if read_failed:
        context_lines.append(f"- 以下图读取失败，已跳过：{'；'.join(read_failed)}")

    # 只列出本次真正用到的产品的读图指引，避免无关信息干扰
    used_products: list[str] = []
    for pick in plan.picks:
        if pick.product not in used_products:
            used_products.append(pick.product)
    guide_lines = ["【读图指引（每类图上有什么、单位是什么）】"]
    for product in used_products:
        meta = PRODUCTS[product]
        guide_lines.append(f"- **{meta.label}**：{meta.guide}")
    guide_lines.append(
        "- 所有图的标题栏都直接写明了起报时间与有效时刻（北京时），读数时以图上标注为准。"
    )

    return (
        "\n".join(context_lines)
        + "\n\n"
        + "\n".join(guide_lines)
        + "\n\n——————————————————\n\n"
        + FORECAST_PROMPT_HEADER
    )


def _build_header(*, now_dt: datetime, plan: Plan, n_images: int) -> str:
    """聊天页显示在分析正文上方的元信息条。"""
    if plan.is_window:
        target = (
            f"{plan.valid_bjt(plan.lead).strftime('%m-%d %H时')}~"
            f"{plan.valid_bjt(plan.lead_end).strftime('%m-%d %H时')}"
            f"（+{plan.lead}h~+{plan.lead_end}h）"
        )
    else:
        target = (
            f"{plan.valid_bjt(plan.lead).strftime('%m-%d %H时')}（+{plan.lead}h）"
        )
    return (
        f"**EC 天气形势分析 ｜ 目标：{target}** "
        f"｜ 起报：{plan.run_label()}  "
        f"｜ 共使用 {n_images} 张图  "
        f"｜ 生成时间：{now_dt.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        f"---\n"
    )


# =====================================================================
# 通用工具函数
# =====================================================================


def _err(msg: str) -> str:
    return json.dumps({"error": msg}, ensure_ascii=False)


async def _status(emit, description: str, done: bool):
    if emit is None:
        return
    try:
        await emit({"type": "status", "data": {"description": description, "done": done}})
    except Exception:
        pass


def _image_to_data_url(image_bytes: bytes, mime: Optional[str]) -> str:
    mime = mime or "image/png"
    b64 = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _trim_white_border(im, tol: int = 247, pad: int = 2):
    """裁掉四周的近白边。

    matplotlib 出图默认留有可观的白边，形势图外圈还有一层画布留白。缩略图宽度被
    "一行两张" 的排版锁死在 400px 量级，白边等于白白吃掉像素预算——裁掉之后同样的
    宽度能多分给图表本体约 5~15%，这是不改前端的前提下最直接的清晰度增益。

    判据是"比 tol 暗"的像素的包围盒。裁不出结果（整张接近纯白）或异常时返回原图。
    """
    try:
        gray = im.convert("L")
        # point() 生成掩膜：暗于 tol 的算内容
        mask = gray.point(lambda p: 255 if p < tol else 0)
        bbox = mask.getbbox()
        if not bbox:
            return im
        left, upper, right, lower = bbox
        w, h = im.size
        bbox = (
            max(0, left - pad),
            max(0, upper - pad),
            min(w, right + pad),
            min(h, lower + pad),
        )
        cropped = im.crop(bbox)
        # 裁过头（只剩零星像素）时判定为误判，退回原图
        if cropped.size[0] < w * 0.5 or cropped.size[1] < h * 0.5:
            return im
        return cropped
    except Exception:
        return im


def _downscale(im, max_width: int):
    """大比例缩小：先整数倍 box 预缩，再 LANCZOS 精修到目标宽度。

    源图很大（形势图约 2000px 宽、单站时序图约 4750px 宽），直接一步 LANCZOS 缩到
    420px 是 5~11 倍压缩，等值线这类 1~2 像素细线会被采样点漏掉、直接淡化消失。
    先用 reduce() 做整数倍面积平均，把比例降到 2 倍以内再精修，细线会被"平均"进
    邻近像素而不是被丢弃，保留下来的信息明显更多。
    """
    from PIL import Image

    w, h = im.size
    new_w = max_width
    new_h = max(1, round(h * (max_width / w)))

    factor = int(w // (new_w * 2))
    if factor > 1:
        im = im.reduce(factor)

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
    return im.resize((new_w, new_h), resample=resample)


def _maybe_thumbnail(
    image_bytes: bytes,
    mime: Optional[str],
    *,
    enabled: bool,
    max_width: int,
    sharpen: bool = True,
    trim_border: bool = True,
) -> tuple[bytes, str]:
    """按 max_width 等比缩小图片，返回 (新 bytes, 新 mime)。

    仅用于聊天里的附件展示。前端 Image.svelte 的 <img> 没有宽度约束、外层是 w-fit，
    所以**显示宽度就等于位图自身的像素宽度**——想让一行排下两张，位图宽度就只能停在
    400px 量级，没法靠加分辨率来提清晰度。因此这里在固定宽度下尽量提升成像质量：
    裁白边省出像素预算 → 两步缩放保住细线 → 锐化补偿重采样带来的边缘衰减。

    送给视觉模型分析的始终是原图，本函数只影响聊天里的预览观感。
    解码失败 / 没装 Pillow / 原图本就够小时，都原样返回，不影响主流程。
    统一用 PNG 无损编码：气象图全是细线和小字，PNG 比 JPEG 清晰得多。
    """
    if not enabled or max_width <= 0 or not image_bytes:
        return image_bytes, mime or "image/png"

    try:
        from PIL import Image, ImageFilter
    except Exception:
        return image_bytes, mime or "image/png"

    try:
        with Image.open(io.BytesIO(image_bytes)) as im:
            im.load()

            has_alpha = (im.mode in ("RGBA", "LA")) or (
                im.mode == "P" and "transparency" in im.info
            )
            # 调色板图直接 crop/reduce 会退化，先转成真彩再处理
            im = im.convert("RGBA" if has_alpha else "RGB")

            if trim_border and not has_alpha:
                im = _trim_white_border(im)

            if im.size[0] > max_width:
                im = _downscale(im, max_width)
            elif not trim_border:
                return image_bytes, mime or "image/png"

            if sharpen:
                # radius 小、percent 高：只提细线与小字的边缘对比，不制造明显光晕
                im = im.filter(
                    ImageFilter.UnsharpMask(radius=0.7, percent=150, threshold=2)
                )

            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "image/png"
    except Exception:
        return image_bytes, mime or "image/png"


# =====================================================================
# 视觉模型选择 & 调用
# =====================================================================


class _NoVisionModelError(RuntimeError):
    """没有可用的视觉模型时抛出，由外层捕获并以友好错误返回给用户。"""


def _model_supports_vision(model: Optional[dict]) -> bool:
    """复用前端规则：info.meta.capabilities.vision 不为 False 即视为支持。"""
    if not isinstance(model, dict):
        return True
    info = model.get("info") or {}
    meta = (info.get("meta") if isinstance(info, dict) else None) or {}
    caps = meta.get("capabilities") if isinstance(meta, dict) else None
    if not isinstance(caps, dict):
        return True
    vision = caps.get("vision")
    if vision is None:
        return True
    return bool(vision)


async def _resolve_vision_model_id(
    *,
    request,
    user_dict: dict,
    valves,
    current_model: Optional[dict],
) -> str:
    """挑出一个支持视觉的模型 ID。优先级：
    1) Valves.summary_model（若存在且支持视觉）
    2) 当前对话所用模型 __model__（若支持视觉）
    3) 系统中第一个被显式标注 vision=true 的模型

    summary_model 配了但用不了（模型下线 / 改名，或被标成非视觉）时不直接报错，
    继续按 2)、3) 兜底；全部落空才报错，并把配置问题一并写进错误信息。
    """
    from open_webui.models.users import Users
    from open_webui.utils.models import get_all_models

    user_obj = Users.get_user_by_id(user_dict["id"])
    if user_obj is None:
        raise RuntimeError(f"找不到用户 id={user_dict.get('id')}")

    if not getattr(request.app.state, "MODELS", None):
        await get_all_models(request, user=user_obj)
    models = getattr(request.app.state, "MODELS", {}) or {}
    if not models:
        raise _NoVisionModelError(
            "当前没有任何可用模型，请先在 open-webui 中配置模型后再调用本工具。"
        )

    configured_id = (valves.summary_model or "").strip()
    configured_problem = ""
    if configured_id:
        if configured_id not in models:
            configured_problem = (
                f"Valves 中配置的 summary_model='{configured_id}' 在系统中不存在或不可用"
            )
        elif not _model_supports_vision(models[configured_id]):
            configured_problem = (
                f"Valves 中配置的 summary_model='{configured_id}' 不是视觉模型"
                "（capabilities.vision=false）"
            )
        else:
            return configured_id

    if current_model and current_model.get("id") in models:
        cm = models[current_model["id"]]
        if _model_supports_vision(cm):
            return current_model["id"]

    explicit_vision = [
        mid
        for mid, m in models.items()
        if isinstance(m, dict)
        and (((m.get("info") or {}).get("meta") or {}).get("capabilities") or {}).get(
            "vision"
        )
        is True
    ]
    if explicit_vision:
        return explicit_vision[0]

    if configured_problem:
        raise _NoVisionModelError(
            f"{configured_problem}，且当前对话所用模型未启用视觉能力，"
            "系统中也没有显式标注 vision=true 的模型可以兜底。"
            "请把 summary_model 改为有效的视觉模型 ID（或留空以使用当前对话模型），"
            "或在聊天里切换到支持图像输入的多模态模型后再调用本工具。"
        )

    raise _NoVisionModelError(
        "当前对话所用模型未启用视觉能力，且 Valves 的 summary_model 未配置。"
        "请：(1) 在工具的 Valves 里把 summary_model 设为视觉模型的 ID；"
        "或 (2) 在聊天里切换到支持图像输入的多模态模型后再调用本工具。"
    )


# qwen3 / deepseek-r1 等"思考型"模型在 thinking 开启时会把推理过程放在
# 「<think> 推理… </think>」块里。我们只需要最终回答，把这些块剥掉；
# 若只出现未闭合的 <think>，则从 <think> 起整段丢弃。
_THINK_BLOCK_RE = re.compile(r"<\s*think\s*>.*?<\s*/\s*think\s*>", re.IGNORECASE | re.DOTALL)
_THINK_OPEN_TAIL_RE = re.compile(r"<\s*think\s*>.*\Z", re.IGNORECASE | re.DOTALL)


def _strip_thinking(text: str) -> str:
    if not text:
        return text or ""
    text = _THINK_BLOCK_RE.sub("", text)
    text = _THINK_OPEN_TAIL_RE.sub("", text)
    return text


async def _vlm_chat_multi_image(
    *,
    request,
    user_dict: dict,
    model_id: str,
    user_text: str,
    images: list[tuple[str, str, bytes, str]],
) -> str:
    """把多张图 + 一段文字作为单条 user 消息发给指定视觉模型，返回文本回复。

    images 每项为 (label, filename, bytes, mime)，label 已包含要素/起报/时效/有效时刻，
    会作为前置文本插到 content 数组里，让模型清楚每张图的含义与顺序。

    【关闭 thinking】三重保险：
      1) /no_think 是 qwen3 chat template 识别的开关，对 vLLM/SGLang/Ollama 都生效；
      2) chat_template_kwargs.enable_thinking=false 是 qwen3 OpenAI 兼容接口的事实标准；
      3) reasoning_effort=none / reasoning={"enabled": false} 覆盖 OpenAI o 系列与部分 router，
         不识别的上游会忽略，多写无害。
    """
    from open_webui.utils.chat import generate_chat_completion
    from open_webui.models.users import Users

    user_obj = Users.get_user_by_id(user_dict["id"])
    if user_obj is None:
        raise RuntimeError(f"找不到用户 id={user_dict.get('id')}")

    content: list[dict] = [{"type": "text", "text": f"/no_think\n{user_text}"}]
    for idx, (label, fname, data, mime) in enumerate(images, start=1):
        content.append({"type": "text", "text": f"\n[图 {idx}] {label} | 文件名：{fname}"})
        content.append(
            {"type": "image_url", "image_url": {"url": _image_to_data_url(data, mime)}}
        )

    form_data = {
        "model": model_id,
        "messages": [{"role": "user", "content": content}],
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_effort": "none",
        "reasoning": {"enabled": False},
    }

    saved_direct = getattr(request.state, "direct", None)
    try:
        request.state.direct = False
        response = await generate_chat_completion(
            request, form_data=form_data, user=user_obj, bypass_filter=True
        )
    finally:
        if saved_direct is None:
            try:
                delattr(request.state, "direct")
            except AttributeError:
                pass
        else:
            request.state.direct = saved_direct

    out = ""
    if hasattr(response, "body_iterator"):
        async for chunk in response.body_iterator:
            data = json.loads(chunk.decode("utf-8", "replace"))
            out = data["choices"][0]["message"]["content"] or ""
        if response.background is not None:
            await response.background()
    elif isinstance(response, dict):
        out = (
            response.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
        )

    return _strip_thinking(out).strip()
