# 实体索引

按**游戏实体**（舰娘 / 皮肤 / 装备 / 技能 / 指挥喵 / BGM）组织的 JSON。
字段布局与 `Fernando2603/AzurLane` 一致，但所有资源直链都指向本数据集，
并且每个实体都带 **EN / CN / JP / KR / TW 五服官方名字**。

两种取用地址等价：

- HuggingFace：`https://huggingface.co/datasets/w3cww/AzurLaneData/resolve/main/entity/<文件>.json`
- GitHub：`https://raw.githubusercontent.com/AzurLaneAssets/AzurLaneData/main/entity/<文件>.json`

## 文件清单与链接覆盖

下表右列是**实际可用的直链数 / 该字段出现在多少条目里**，由生成脚本按真实产物统计，不是估计值。

| 文件 | 条目 | 内容 | 可用直链 |
|---|---:|---|---|
| [`ship_names.json`](ship_names.json) | 931 | 舰娘编号 → 五服名字（EN/CN/JP/KR/TW） | — |
| [`bgm.json`](bgm.json) | 604 | BGM 元数据：标题、时长、码率、直链 | link 598/604 |
| [`bgm_link.json`](bgm_link.json) | 598 | BGM 名 → 音频直链 | link 598/598 |
| [`equipment.json`](equipment.json) | 937 | 装备：名字、描述、稀有度、属性、技能、图标 | icon 937/937 |
| [`equipment_icon.json`](equipment_icon.json) | 937 | 装备 ID → 图标直链 | link 937/937 |
| [`equipment_skill.json`](equipment_skill.json) | 190 | 装备技能：名字与描述 | — |
| [`meowfficer.json`](meowfficer.json) | 36 | 指挥喵：名字、属性、技能、立绘 | banner 36/36 · icon 36/36 · image 36/36 |
| [`meowfficer_list.json`](meowfficer_list.json) | 36 | 指挥喵数组版 | banner 36/36 · icon 36/36 · image 36/36 |
| [`meowfficer_talent.json`](meowfficer_talent.json) | 171 | 指挥喵天赋：名字、效果、图标 | image 159/171 |
| [`meowfficer_talent_list.json`](meowfficer_talent_list.json) | 171 | 指挥喵天赋数组版 | image 159/171 |
| [`ship_skin.json`](ship_skin.json) | 900 | 舰娘 → 全部皮肤（含五服名字、立绘、Q版） | background 1,448/2,629 · background2 273/2,629 · banner 2,533/2,629 · bgm 78/2,629 · chibi 2,445/2,629 · icon 2,532/2,629 · painting 2,539/2,629 · painting_n 1,371/2,629 · qicon 2,523/2,629 · shipyard 2,534/2,629 |
| [`ship_skin_list.json`](ship_skin_list.json) | 900 | 舰娘皮肤数组版 | background 1,448/2,629 · background2 273/2,629 · banner 2,533/2,629 · bgm 78/2,629 · chibi 2,445/2,629 · icon 2,532/2,629 · painting 2,539/2,629 · painting_n 1,371/2,629 · qicon 2,523/2,629 · shipyard 2,534/2,629 |
| [`skill.json`](skill.json) | 2,925 | 技能：名字、描述、图标、五服名字 | icon 2,839/2,925 |
| [`skill_icon.json`](skill_icon.json) | 2,925 | 技能 ID → 图标直链 | link 2,839/2,925 |
| [`skin.json`](skin.json) | 2,878 | 皮肤 ID → 立绘、横幅、Q版、图标直链 | background 1,341/2,878 · background2 243/2,878 · banner 2,584/2,878 · bgm 78/2,878 · chibi 2,510/2,878 · icon 2,706/2,878 · painting 2,753/2,878 · painting_n 1,351/2,878 · qicon 2,584/2,878 · shipyard 2,603/2,878 |
| [`skin_list.json`](skin_list.json) | 2,878 | 皮肤数组版 | background 1,341/2,878 · background2 243/2,878 · banner 2,584/2,878 · bgm 78/2,878 · chibi 2,510/2,878 · icon 2,706/2,878 · painting 2,753/2,878 · painting_n 1,351/2,878 · qicon 2,584/2,878 · shipyard 2,603/2,878 |
| [`voiceline.json`](voiceline.json) | 2,878 | 皮肤 ID → 台词事件（文本 + 语音直链） | link 37,300/50,412 |
| [`voicelink.json`](voicelink.json) | 2,878 | 皮肤 ID → 台词事件语音直链 | link 37,300/37,300 |

## 字段说明

`skin.json` / `ship_skin.json` 里每个皮肤条目：

| 字段 | 含义 | 来源资源 |
|---|---|---|
| `names` | 五服名字 | 五服配置表 `ship_skin_template` |
| `painting` | 立绘（含背景） | `shared/painting/painting/<painting>.png` |
| `painting_n` | 无装备立绘 | `shared/painting/painting/<painting>_n.png` |
| `banner` | 商店横幅 360×80 | `ui/<CLIENT>/herohrzicon/<painting>.png` |
| `chibi` | Q 版小人（骨架渲染） | `shared/char/char/<painting>/spine/rendered/` |
| `icon` | 方形头像 | `ui/<CLIENT>/squareicon/<painting>.png` |
| `qicon` | 圆形头像 | `ui/<CLIENT>/qicon/<painting>.png` |
| `shipyard` | 船坞立绘头像 | `ui/<CLIENT>/shipyardicon/<painting>.png` |
| `background` | 皮肤场景背景 | `ui/<CLIENT>/bg/star_level_bg_<bg>.png` |
| `background2` | 第二背景 | 同 `background`，取 `bg_sp` |
| `bgm` | 皮肤专属 BGM | `shared/audio/cue/bgm-<track>/` |

`voiceline.json` 的每个事件是 `{"link": ..., "line": "<英文台词>"}`；
`voicelink.json` 是同一份数据的纯直链扁平版。BGM 时长为秒，码率单位 kbps。

## 为什么有些字段是 null

null 表示**游戏里不存在对应资源**，不是映射失败：

| 字段 | 空缺原因 |
|---|---|
| `background` / `background2` | 只有带场景的皮肤才有 `bg` 字段，默认皮肤没有 |
| `painting_n` | 只有部分立绘出了无装备变体 |
| `banner` / `chibi` | 联动、改造未实装的皮肤没有横幅或 Q 版骨架 |
| `skin.bgm` | 仅 78 个皮肤配了专属 BGM |
| `skill.icon` | 少量内部/占位技能从未发放图标 |

## 自检

每个链接都用 Hub 的对象清单核过一遍（不会出现 404）。重新核对：

```bash
HF_TOKEN=... python tools/check_links.py --dir entity
```

## 用法

```python
import requests
base = "https://huggingface.co/datasets/w3cww/AzurLaneData/resolve/main/entity/"
ships = requests.get(base + "ship_names.json").json()
print(ships["20101"])          # 女将 / Amazon / アマゾン / 아마존 / 女將

skin = requests.get(base + "skin.json").json()["201010"]
print(skin["names"]["CN"], skin["painting"], skin["chibi"])

voice = requests.get(base + "voicelink.json").json()["201010"]
print(voice["home"])
```

舰名、技能名等文字来自五服官方配置表（`AzurLaneLuaScripts`），
资源来自本数据集解包产物；图片字段均由配置表的 `painting` / `bg` 字段推导，不是人工对齐。
