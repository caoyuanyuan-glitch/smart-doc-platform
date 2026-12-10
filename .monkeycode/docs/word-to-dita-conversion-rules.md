# Word to DITA Conversion Rules

适用范围：当前项目的 Word/WPS 转 DITA 批量转换、InDesign（IDML）转 DITA 批量转换，以及原生 Markdown（`.md` / `.markdown`）转 DITA。Note、列表、表格、图片与验收规则共用；源格式差异写在各自的解析章节。

## 目标

- 输出结构以源 Word 为准。
- 文本内容保持原文语义与顺序。
- 仅在 IME/DITA 平台需要的地方做结构适配。

## 模板复用规则

- `Cover` topic 直接复用参考 DITA zip 包中的原始 topic。
 - 复用模板封面时，从源文档写入封面字段：Part No. / Serial number（手册编号）、Item / 手册名称、Version、Product model、产品名称。
 - 手册编号取文件名中的 `H-xxx-xxxxxx-xx`。
  - 英文手册名称：文件名或正文含 `User Manual` 则为 `User Manual`，含 `System Guide`（不含快速操作指南）则为 `System Guide`，其余为 `Instructions for Use`。中文默认为 `使用说明书`，系统操作指南为 `系统操作指南`。
  - 文件名或正文含 `Product Manual` 时，英文手册名称为 `Product Manual`。
  - 版本取正文 `The manual version is X` / `The version of the instructions for use is X` / `手册版本为 X`。
  - 产品型号取文件名中 `DNBSEQ-` 之后的型号，例如 `DNBSEQ-G400RS` 写入 `G400RS`。
  - 无 `DNBSEQ-` 时，产品型号可取正文中的 `αCube BioXpert` / `alphaCube BioXpert`。
  - 封面公司名取源 Word 中的 `Shenzhen/Wuhan/Qingdao … Co., Ltd.`，写入 Cover 的 `outputclass="company"`。
  - Word 封面文本框（python-docx 正文遍历读不到）也参与封面字段抽取，例如 `No. H-020-001284-00`、`Ver. 1.0`。
  - 产品名称取「本说明书适用于…」或 `applicable to …` 句中的产品名。
- 复用模板封面 topic 时，源 Word 的封面不再单独生成 topic，也不在 ditamap 中重复挂载。
- 源 Word 的 `Version History` / `版本记录` 正文（含修订表）必须写进该 topic；复用模板封面时不得把这份内容带进 Cover 后丢掉。
- 默认仍由源文档提供 `关于说明书` / `About this manual` 与 `Version History` / `Revision history`。当任务要求「直接复用参考包的扉页」时，改为原样复用参考包的 About、Revision history 与 Safety 章节，不再按源 Word 生成对应章节；封面字段仍从源文档写入 Cover。英文 About 可见标题改为 `About the instructions for use`，公司名按源文档改写。
  - 复用英文 About 时，ditamap 的 `navtitle` / `cms:title` 同步改为 `About the instructions for use`，不得保留模板的 `About the guide`。
  - IME 目录读 topic 的 `cms:title`。英文包复用参考 Safety / Cover 后，必须把中文或模板残留标题改成英文截图用词，并同步可见 `<title>` 与 ditamap `navtitle` / `cms:title`：`通用安全`→`General safety`，`电气安全`→`Electrical safety`，`机械安全`→`Mechanical safety`，`配件安全` / `Component safety`→`Components safety`，`生物安全`→`Biological safety`，`外箱`→`Packaging`，`仪器`→`Device`，`标签`→`Label`，`说明书` / `Guide`→`System guide`，`版本记录`→`Revision history`，`封面_EN-RUO` / `Cover_EN-RUO`→`Cover`，`Conventions used in this manual`→`Conventions used in this guide`。
- 验收时源 Word 的封面标题与封面正文不计入标题结构和内容完整性比对范围。
- `booklists/toc` 继续复用参考 DITA zip 包。
- `Manufacturer information` 按源 Word 生成，不复用模板 appendix 内容。
 - `<frontmatter>` 内顺序为：封面（Cover）、`关于说明书`、`版本记录`，以及源文档中的 `About the sequencing set`；这些 topic 与封面平级，排在封面之后，不嵌套在封面下。
- `制造商信息` / `Manufacturer information` 不是固定前部 topic：IDML 中 `Title-Appen. n` 样式、以及 Word 中的 `Manufacturer information` / `Technical specifications` 输出为正文之后的 `<appendix>`。
- Word 产品手册中 `Operation` / `操作` 与 `Product overview` 平级，输出为独立 `<chapter>`，不挂在产品概述下。
- 英文手册不输出 `Hazardous Substances Table`。
  - Word 中该节标题及其后表格一并丢弃，不得并进 Manufacturer 附录。
- `Index` / `索引` 不生成正文 topic；ditamap 输出 `<backmatter>` > `<booklists>` > `<indexlist/>`。

 - 参考包若是快速操作指南（frontmatter 只有封面 topic，没有关于说明书和 toc），输出包跟随参考包：封面 topic 复用参考包结构，不生成关于说明书，不挂 booklists/toc。源 MD 标题前的适用平台并入第一章正文；文档日期写入封面「修订日期」，不再并入第一章。用户已填的封面字段（手册名称、编号、修订日期、版本）按该封面输出。

- 英文输出的章节、topic 标题使用 sentence style：首字母大写，其余小写；ZARC、FASTQ、GZIP、CLI 等专有名词和缩写保留。封面标题与书名不改。
- 快速操作指南英文包的命令速查表输出为 `<chapter>`，下挂 chapterTopic，不用 `<appendix>`。

## Word 预处理规则

- `.wps` 如本质为 OOXML 压缩包，可按 `.docx` 链路直接处理。
- 旧版二进制 `.doc` 没有解析器，必须先另存为 `.docx` 或 `.wps`；前端源文件选择不再接受 `.doc`。
- Word 可随源文件一起上传配图 zip 或图片：按文件名中的图号与正文图片顺序配对，替换 `word/media`，输出文件名保留源图片名；配图数量与正文图号不一致时不替换，并在验收结果中说明。
- Word 自带目录块不进入 DITA 正文。
- 纯页码段落不进入 DITA 正文。
- Word 页眉页脚、空白页占位（`This Page Intentionally Left Blank`）以及 `Hazardous Substances Table Manual` / `Manufacturer Information Manual` 这类章节名+Manual 页眉不进入 DITA 正文；单独一行 `Manual` 同样丢弃。`Product Manual` / `User Manual` 是手册名称，保留。
- Word 里因排版产生的句内断行需要自动合并，避免一句话被切成多段。
 - 转换前先接受全部修订：保留 `w:ins` / `w:moveTo` 中的文本，去掉 `w:del` / `w:moveFrom`。python-docx 默认读不到插入修订里的 run，不接受修订会丢字或把步骤编号读残。

## 标题与结构规则

- DITA 层级按源 Word 标题层级建树，章节结构需要与 Word 层级 100% 一致。
 - 标题下没有正文、只带子 topic 的父标题输出为 ditamap 中的 topicref 结构节点：不生成 `.dita`，topicref 不写 `href` / `keys` / `cms:template`。IME 类型为 topicref，正文写在子 topic 中。例如「进行前期准备」下只有「准备耗材」等内容 topic 时，「进行前期准备」本身用 topicref。系统操作指南见「系统操作指南特例」，空父标题仍生成真实 topic。
- 无正文的叶子 topic 仍生成真实 topic，`conbody`/`body` 至少放一个空 `<p>`，避免 IME 打开时报「加载文档内容失败:undefined」。
- 源 Word 里仅作分组、没有正文的 `Appendix` / `附录` 父标题不生成 topic，也不进入 ditamap。
- 其下每个附录提升为独立 `<appendix>`：容器 `navtitle` 为附录名，先挂同名 `chapterTopic`，再挂该附录的子 topic；叶子附录的正文写在该 `chapterTopic` 中。
- `Revision history` 视为真实章节。
 - `Version History` 与 `Revision history` 同义，视为真实章节，挂在 `<frontmatter>` 中与 Cover、关于说明书平级；不得随复用封面一起丢弃。
- `Contents` 视为目录，不视为正文章节。
- `Formula N ...` 和包含等式的公式行保留在正文中，不拆成 topic。
- `Cover` 正文里的产品编号、版本号等短行优先留在封面正文，不单独生成 topic。
- 标题不保留手工编号：`第一章`、`2.1`、`3.1.1`、`附录A`、`B-1` 等前缀在转换时去掉，编号由 IME 样式自动生成。
- 去掉编号时不能误伤正文数字：`3'RNA`、`1.13×`、`2.0 mL` 这类以数字开头的内容保持原样。
- 只有 Word 标题样式（以及既有的短标题、括号标题启发式）才生成 topic，以下内容保留为父 topic 正文：
  - 紧跟表格的整行加粗标签，例如 `常温试剂`、`低温试剂`、`试剂槽试剂`、`细胞相（1.13×）`。
  - 英文同类表格分组标签同样保留为正文，例如 `Cell phase (1.13×)`、`Magnetic bead phase (1.13×)`。
  - 产品套装型号行，例如 `MGISEQ-2000RS 高通量测序试剂套装(FCL PE100) (Cat. No. 1000012554)`。
- 带 Word 编号的短段落，例如 `cDNA产物扩增循环数参考`；它属于编号列表项，不是章节标题。
 - 源 Word 未套标题样式时，仍识别大纲标题：`第N章 标题`、`附录A 标题`、`3.1 实验前准备`、`5. 连接产物回收`，以及拉丁词后接中文的小节如 `6.2 cDNA扩增操作流程`。
 - 编号步骤句保持正文，即使紧挨表格：句中或句末含 `。，；` 的段落（如 `3.8.1将试剂转移到制备卡的特定孔位。`、`7.2.1 取新的0.2 mL PCR管…体系如下：`）不升成 topic。
 - IDML 嵌套列表的父项（`[[LVL:n]]` 加 `- ` / `1. `）即使短、无标点，也保持为列表项，不得升成独立章节。例如 `Required concentration` 作为 `Bulleted list:Level 2` 父项时，输出 `<li><p>Required concentration</p>` 下挂子列表，不生成独立 topic。
 - 仅编号行（`9.2.2`、`9..2`）即使紧挨表格，也保持为普通 `<p>`，不升成 topic。
 - 源稿破损编号 `9..4 测序参数` 升为所属测序平台章节下的「测序参数」子 topic。
  - 附录中 `DNA Clean Beads使用前注意事项`、`DNA Clean Beads操作注意事项` 升为该附录的子 topic。
  - 标题含 `操作注意事项` 且正文是连续段落（无现成列表/表/note）时，这些段落转为 `<ul><li><p>…</p></li></ul>`。
  - 附录中标题仅为 `使用规则` / `B-1 使用规则` 的小节并入附录正文，不单独生成子 topic。
 - 复用模板「关于说明书」时，topic 的 `cms:title` 必须与可见 `<title>` 一致，不得保留占位值 `新的sDitaConcept`。

## IME 主题类型

- 封面使用 `sCoverTopic`。
- 章容器下挂的章级 topic 使用 `chapterTopic`。
- 其余所有生成 topic 一律使用 IME 主题类型 `sDitaTopic`（根元素 `<topic>` / `<body>`）和编号前缀 `DTO`，包括原按标题关键词判为 concept / task / reference 的小节。
- IME 按编号前缀显示类型：`DTO` 为「主题 Topic」，`DTC` 为「主题 Concept」。正文小节不得再生成 `DTC` 或 `sDitaConcept`。
 - XML 已是 `sDitaTopic` 但文件名 / `cms:number` 仍为 `DTC` 时，IME 仍显示「主题 Concept」，必须把 IME 编号前缀改成 `DTO`。
 - 改写已有 IME 导出包时，下列位置必须一起改前缀与模板：`.dita` 文件名、`cms:number`、ditamap 的 `href` / `keys` / `cms:template` / `cms:imesofttype`、正文 `<xref>` 的 `href` / `keyref`、`jsonData.json`（`code`、`fileName`、`softType`、`iba_keys`）、`infotree.xml` 及其 `out/` 副本。只改 `.dita` 时 IME 仍按 jsonData / infotree 的旧前缀显示类型。
 - 占位编号（如 `cms:keys="DTC041001"`、`cms:placeHolder`）可保留；已分配的 IME 编号（如 `DTC048831`）改为 `DTO048831`。
 - 封面与章级保持 `sCoverTopic` / `chapterTopic`，不改成 Topic。
 - 编号前缀从 `DTC` 改为 `DTO` 后，IME 按原编号匹配不到节点，导入时选新增。

## IME 包改写注意事项

- 改已导入的 IME zip 时，只替换真正改过的文件；其余条目从原 zip 原样拷贝，保留文件名、UTF-8 flag、压缩方式和字节。
- 整包解压再重新 zip 会把 `image/` 下中文文件名打成乱码（如 `G027438_绿色.svg`）。IME 随后报「解析xml文件失败！」，因为 `href` 找不到原图。
- 改完后核对：文件名列表与原包一致；未改文件的字节与原包一致；不要额外写入 `image/` 这类空目录项。
- 改主题类型时仍须同步 `.dita` 文件名/`cms:number`、ditamap、`xref`、`jsonData.json`、`infotree.xml`（含 `out/` 副本）。

## 系统操作指南特例

判定：源文件名或标题含 `系统操作指南` / `System Guide`。`快速操作指南` / Quick Guide 与使用说明书走原规则。

- 标题下没有文字描述、只带子 topic 的主题仍生成真实 topic（空 `<p>`），ditamap 带 `href`，交叉引用指向该主题本身。
- xref 后面的句号（`。` / `.`）留在 `<p>` 里，不得包在 `<i>` 中。例如 `<xref .../>。</p>`。
 - 交叉引用页码由 IME 按目标 topic 编号生成；源页码为 `0` 或空时不要写进标记。该句号规则对全部手册生效。

## 列表规则

- 有序步骤列表转换为 `ol` 时保持连续。
- 编号列表项即使很短且没有标点，也要保留列表编号，不能因为"短文本"被降级为普通段落。
 - Word `List Paragraph` 样式即使未写 `numPr`，也按项目符号输出；`文库适配测序平台：` 这类标签段落后的符号项嵌套为 `ul` 内的 `ul`。
  - Word `numId=0` 关闭编号：该段接到上一项，不新开列表项，保持 Scenario 等步骤 `ol` 连续。
 - 测序试剂准备里，`测序仪：…` 与 `测序前请仔细阅读…` 输出普通 `<p>`，中间试剂套装名称保持 `<ul>`。
 - 正文里手打的大纲步骤（`3.2.1 …`、`4.1.3.2 …`）转为 `ol`，去掉手工编号；步骤之间的 `注意`/`提示` 仍挂在所属 `<li>` 内。仅编号行（`9.2.2`）和标题句不转。
- 步骤下的图片、表格、note 挂到对应步骤项下。
- 图片、表格、note 不打断同一个 `ol`。
- 步骤之间穿插的 note 必须挂到它所属的那个步骤项内，不能把整个 `ol` 吞进 note。
- 只有标签的 note（如单独一行 `注意：`）例外，它继续包裹其后的列表作为 note 正文。
- Word 操作步骤中的加粗强调文本需要保留并转换为 `b` 标签。
- IDML 的 `Bulleted list`/`Numbered list` 列表项即使正文字面命中 note 关键词（如 `警告`、`注意`、`切勿`），也必须保留为普通列表项：IDML 的警告/注意以提示框表格表达，列表项不得被提升为 note 并折叠进上一条。
- 一个 IDML 列表段落里的每一项（含 `<Br/>` 分隔出的步骤）必须各自成项，不得把多项合并进同一个 `<li>`。

- `ul` / `ol` 的每个条目文本都包在 `<p>` 里：`<li><p>…</p></li>`。嵌套列表、note、图片、续段仍挂在该 `<li>` 内、条目 `<p>` 之后。
 - 原生 Markdown 中，列表项后缩进的续段仍挂在该 `<li>` 内；空行之后未缩进的独立段落结束当前列表，不得挂到上一项。Word/IDML 的列表续段策略不变。

### UI 控件（`uicontrol`）

- 凡源文件中出现在界面上的文本都归入 `uicontrol`，既包含按钮、字段、页签等短控件名（`【登录】`、`【测序类型】`、`【确定】`），也包含对话框里的整句提示（如 `【请确认是否退出测序？已装载的耗材不可复用】`）。
- 中文源用 `【】` 包裹屏上文本；输出为独立的 `<uicontrol>文本</uicontrol>`，只取括号内文本（`【】` 由 IME 自动渲染）。
- 英文源的屏上控件用 `Silk screen` 字符样式标记（该样式自带加粗外观），等价于中文的 `【】`；同样输出 `<uicontrol>`。加粗的英文操作步骤文本也按屏上控件处理。
 - 英文 Word 源若用方括号包裹屏上文本（如 `[DNBelabC-YellowR16]`、`[Login]`），同样输出 `<uicontrol>`；纯数字方括号（`[1]`、`[12]`）不是控件名。
- 英文方括号转 `uicontrol` 时，内部转换标记保持原样：`XREF:`、`NOTE:`、`TABCAP`、`FIGCAP`、`TWIDE:`、`COLW:`、`THEAD:`、`LVL:`、`SPAN:`。
 - 英文方括号转 `uicontrol` 时，内部转换标记保持原样：`XREF:`、`NOTE:`、`TABCAP`、`FIGCAP`、`TWIDE:`、`COLW:`、`THEAD:`、`LVL:`、`SPAN:`、单元格段落分隔 `P`（`[[P]]` 不得变成 `<uicontrol>P</uicontrol>`）。
- `【N】`（数字起首）是 note 的条目序号，不是控件名，保持原样交由 note 条目合并逻辑处理。
 - 英文 Word 的 `[N]`（如 `[1]`、`[12]`）与中文 `【N】` 同类，是 note 条目序号，不是控件名。
 - 英文 `Silk screen` 样式名按连字符与空格等价匹配，覆盖 `Silk-screen-in para.-EN`、`Silk-screen-in general table-EN`、`Silk-screen-in warning table-EN`。
 - 英文方括号转 `uicontrol` 时，跳过内部列表标记：`UL`、`/UL`、`OL`、`/OL`、`LI`、`/LI`，避免 `[[/UL]]` 被拆成带 `uicontrol` 的残片。
- `uicontrol` 去首尾空白；纯空格的对屏文本段保留为普通空格，不生成空控件。
 - IDML 与中文源去掉 `uicontrol` 标签两侧的源空格：IME 会给控件加上 【】，源里的左右空格会变成双倍间隙。输出写成 `click<uicontrol>Start</uicontrol>button`。
  - 英文 Word 源保留 `uicontrol` 两侧的源空格，IME 英文不加 【】。

### 术语（`term`）

- 源文件中的蓝色试剂名输出为 `<term>`。
- IDML 用字符样式 `Reagent name` / `Reagent name_EN` 标记（该样式自带蓝色外观），等价于正文里的蓝色试剂名。
- 解析阶段写成 `[[TERM]]试剂名[[/TERM]]`，DITA 阶段还原为 `<term>试剂名</term>`。
- 试剂名保持原文，包括空格与大小写（如 `Conversion Enzyme`）。
- 同一字符 run 已是屏上控件（Silk screen / `【】`）时输出 `<uicontrol>`，控件优先于术语。

### 索引（`indexterm`）

- IDML 索引标识（`PageReference` / `ReferencedTopic`）转为 `<indexterm>`；层级用 `Topicn` 切分后嵌套，如 `计算机/控制软件` 输出 `<indexterm>计算机<indexterm>控制软件</indexterm></indexterm>`。
- `<indexterm>` 直接包裹正文中的索引条目内容，放在 `body` / `conbody` 里该词出现的位置。例如 `如保险丝损坏` 输出 `如<indexterm>保险丝</indexterm>损坏`。
- 不得抽到 topic 标题下的 `<prolog><metadata><keywords>`；topic 不为此生成空 `prolog`。
- `<indexterm>` 的文本就是可见正文，不要在标签旁再重复写一遍索引词。
- 索引词本身是屏上控件时，在 `<uicontrol>` 内包裹：`<uicontrol><indexterm>ChipProductivity(%)</indexterm></uicontrol>`。
 - 相邻的 `<indexterm>Upload</indexterm><uicontrol>Upload</uicontrol>` 同样收成控件内包裹，不得并排重复。
- 只包裹该 topic 正文里的首次出现；不要写进 `href` 等属性。
- InDesign 生成式索引（`Title:Index` 字母头和页码列表）不进正文。「索引」章不生成空 topic，ditamap 输出 `<backmatter>` > `<booklists>` > `<indexlist/>`，由 IME 根据 indexterm 自动生成索引页。

## Note 规则

### Note 类型判定（统一口径）

- 警告类内容输出 `type="warning"`：文本标签 `警告`、`小心`、`请勿`、`切勿`，以及英文 `Warning`、`Danger`。
- 注意类内容输出 `type="caution"`：文本标签 `注意`，以及 `Caution`。
- 提示类内容输出 `type="tip"`：文本标签 `提示`、`Tips`，英文 Word 的 `Note:`（研究用途声明除外，见「文本标签」），以及无法判定为警告或注意的内容。
  - 中文 `停止点` 与英文 `StopPoint` / `Stop point` 同类，输出 `type="stoppoint"`。
- 未指定类型的普通 note 默认 `type="tip"`。
- 上面三条对「文本标签类」note 生效；IDML 提示框则以图标判定类型（见下），不按正文文字改类型。
 - 生物风险类提示框输出 `type="biological_risk"`：图标文件名含 `biological` / `biohazard` / `bio-risk`（如生物安全、测序工作流程中的生物风险图标）。该类型优先于通用 `warning`。

### 文本标签

- 中文 note 识别标签词：`注意事项`、`其他注意事项`、`注意`、`提示`、`警告`、`小心`。
  - 中文另识别 `停止点`，输出 `type="stoppoint"`。
- 英文 note 识别标签词：`Warning`、`Caution`、`Tips`、`Danger`、`StopPoint`、`Stop point`。
  - 英文 Word 另识别 `Note:`，按提示类输出 `type="tip"`。
  - 英文 `Note:` 正文若是研究用途声明（含 `research use only` 或 `not for clinical diagnosis`，如 `This device is for research use only and not for clinical diagnosis.`），输出 `type="warning"`。
- 英文普通 `Do not ...` 句子保持正文段落。
  - Word 提示框常把两张小图标和正文放在同一段、且没有 `Note:` / `Warning:` 标签：丢掉图标后，`Do not …` 前补 `Warning:`，其余前补 `Note:`，再按文本标签转 note。列表项里只有一张小图标仍作句内按钮。
 - 中文 `请勿…` / `切勿…` 只有写成 `请勿：` / `切勿：` 标签时才升为 warning note；句中或句首无冒号的祈使句（如 `请勿将其置于室温以上的环境中。`）保持 `<p>`。
 - Word 无序列表项即使句中含 `请勿` / `切勿`，仍保持 `<li>`，不得因关键词升为 note。
- note 图标图片不输出到最终 DITA。
- Word 提示框常把灯泡/注意图标放在首条列表项里。去掉这些 note 图标后，整组无序列表输出为 `<note type="tip">` 包住 `<ul>`（如试剂套装组分清单表前的三条提示）。
 - 标题本身已是 `注意事项` / `Precautions` 的 topic，正文列表保持 `<ul>`，不得再整体包一层 `note`。
- 标签词被加粗包裹（如 `[[B]]注意：[[/B]]正文`）时仍按 note 处理，标签词丢弃。
- 标签词前若有多余的加粗空格（如 `[[B]] [[/B]][[B]]注意：[[/B]]正文`，Word 排版残留），仍按 note 处理；markdown 生成阶段也不再为纯空白加粗 run 添加 `[[B]]`/`[[/B]]`。
- note 内不输出加粗：源 run 即使整行加粗，也只保留文本（如 `[[B]]注意：请先进行样本加载[[/B]]` 输出 `<note type="caution"><p>请先进行样本加载</p></note>`）。
- 只有标签的 note（如单独一行 `注意：`）吸收其后连续的 `【N】` 条目，合并为同一个 note。
 - 标签后的 `例：` / `例如：` 与后续 `【N】` 同属该 note，合并进同一个 `ul`。
- note 内的 `【N】` 条目合并为同一个 `ul`，每项转为 `li`。
  - `【N】` 整行加粗（`[[B]]【1】…[[/B]]`）时同样并入 note 内列表；标签后的空加粗 run 不输出空 `<note>`。
  - 连续 `【N】` 段即使没有前置 `注意：`，也合并为一个 `caution` note 内的 `ul`。
 - 英文 `Note:` 同样吸收其后连续的 `[N]` 条目（含 `Note: [1] ...` 写在同一行、`[2]` 另起一行的写法），合并为同一个 note 内的 `ul`/`li`。
- note 内每个句段各自一个 `<p>`；note 内 `ul` / `ol` 的每个条目同样写成 `<li><p>…</p></li>`。
- IDML 提示框正文若采用 `Warning sentence list` 等“句子列表”样式，段落内由 `<Br/>` 分隔的每句话各成一个列表项，整体输出为 note 内的 `<ul><li><p>…</p></li></ul>`；普通提示框正文仍按 `<p>` 输出。

### IDML 提示框（callout box）

- IDML 中警告、注意、提示以“提示框”形式出现。真实版式常见为 **两列表格**：第 0 列只放符号图标（`ParagraphStyle` 常为 `Text:Symbols-*`，格内无正文），第 1 列放正文（`ParagraphStyle` 常为 `Table:Warning sentence-*`、`Table:Single sentence-*`）。也有退化为单列或 1×1 的形态。判定口径：表格 `HeaderRowCount=0` 且列数 ≤2、首列单元格在各行都没有正文文本（只含图标/符号样式）时，视为提示框。
- 这类表格必须输出为 `<note>`，不能输出为无标题表格。
 - 单元格带红/灰填色的单列表（如 `Single sentence-EN-RUO` 红底声明）保持为表格并写 `vf:bgcolor`，不转成 note。
- note 类型由符号图标文件名判定：
  - 图标名含 `Danger` → `type="danger"`（优先于 warning）。
  - 图标名含 `Warning`、`warn` → `type="warning"`。
  - 图标名含 `Caution` → `type="caution"`。
  - 图标名含 `Tips`、`icon_note`，或无图标 → `type="tip"`。
  - 图标名含 `biological`、`biohazard`、`bio-risk` → `type="biological_risk"`（优先于 warning）。
  - 图标文件名含 `Tips` 时，即使段落样式名含 `Warning`（如 `Warning sentence list`），仍输出 `type="tip"`。
- 提示框内多段正文合并为同一个 note，每段一个 `<p>`；图标列不输出。
- 相邻的两个提示框必须各自成独立 `<note>`，不能合并为一张多行表格；表格之间的空行即结束当前表格。
- 提示框类型只看图标/样式，正文文字不改类型；即图标为 `Tips` 时，即使正文含 `切勿`，仍为 `type="tip"`（与参考包保持一致）。
- 提示框位于步骤列表内时，note 挂到所属 `<li>` 内，不打断 `ol` 编号；位于列表末尾的提示框挂到最后一个 `<li>`。

## IDML 源解析规则
- IDML 段落样式映射到标题层级：`Title-L<n>`（可带 `For reagent kit only:`、`Operation guide:` 等前缀）为第 n 级标题；`Title in first page`、`Title-Appen` 视为一级标题。
 - 第一章 Precautions 里独立成行的 `icon_warning` / `icon_caution` / `icon_danger` / `icon_note` 后若紧跟项目符号列表或警告正文，输出为 `<note>` 包住 `<ul>` 或 `<p>`，丢弃这些 note 图标，不得把图标挂进上一列表末项或输出为 `<fig>`。note 类型按图标文件名判定。
  - 章标题（`Title-L1`）后、下一节标题前若出现 danger/warning 提示框，插入子标题 `注意事项`（英文手册为 `Precautions`），把这些提示放到该子 topic，不留在 chapter 正文。
- 同一 `Title:L<n>` / `Title-L<n>` 段落内用 `<Br/>` 分隔的多个短标题，输出为多个同级标题；`<Br/>` 后以句号等收尾、不像标题的句子落为正文。
- 索引中单独成行的拉丁字母（如 `B`、`C`）保持正文，不升级为独立 topic。
- 目录样式（`Contents :*`、`TOC*`）丢弃，目录由 IME 重新生成。
- 页眉页脚、空白页标记、`$ID/NormalParagraphStyle` 等无正文内容的 story 整体丢弃。
- 表格使用 `<Table>` 直接子节点 `<Cell Name="col:row">` 定位（**第一段是列、第二段是行**，与 `ColumnCount`/`RowCount` 及真实文档一致），不用嵌套的 Row→Cell 结构。曾误按 `row:col` 解析，会把整张表转置，必须避免。
- 表格合并单元格：单元格 `ColumnSpan>1` / `RowSpan>1` 时，markdown 阶段保留 `[[SPAN:colspan,rowspan]]` 标记，被覆盖格输出 `[[SPANC]]`；DITA 阶段还原为 `namest`/`nameend`（列合并）与 `morerows="rowspan-1"`（行合并）。含合并单元格的 IDML 表格不再套用 Word 的“删除重复首行/合并首列”启发式。
- 表题：IDML 用 `Table-title` 样式（经 `[[TABCAP]]` 标记传递），DITA 阶段提升为 `<table><title>表题</title>`，由 IME 重新编号。
- 表头行数由 `HeaderRowCount` 决定：解析阶段输出 `[[THEAD:n]]` 标记，DITA 阶段把前 n 行全部放入同一个 `<thead>`。两行表头必须保留两行，不能只取第一行或把第二行降到 `<tbody>`。
- 表格单元格内的图标（如 `icon_emergencystop.ai` 状态图标）必须保留为该 `<entry>` 内的 `<image>`，不得因为单元格没有正文而丢弃；单元格文字与嵌套表格正文只输出一次。
- 段落内可锚定提示框表格（`ParagraphStyleRange → CharacterStyleRange → Table`）：必须先输出段落自身文字，再输出锚定表格，不能因嵌套表格跳过段落正文。
 - 图片由外部链接引用（`Link` 元素），常见 `.ai`/`.png`；同名 `.svg` 视为其可用的替代资源。源 zip 含 `.idml` 与同级 `Links/`，`Links/` 放与链接主干同名的 `.svg`（`.ai` 按同名 `.svg` 替换）。匹配时去掉导出后缀 `_g99_32`、`-01` 等变体（如 IDML `icon_status bar_negative pressure_normal_g99_32.svg` 对齐包内 `icon_status bar_negative pressure_normal.svg`，`button_pause_click-table20.ai` 对齐 `button_pause_click-table20-01.svg`）。无对应 `Links/` 文件时，回退使用 IDML 内嵌 XMP JPEG 预览（覆盖未打包的 `.ai` 以及无 `Link` 的内联 PDF 图标，如 `icon_status sequencing`、`icon_run_E25 kit`、`image_installliquidwastebox`）。
- IDML 故事里的 `PDF` / `Image` / `EPS` 即使 `Link` 缺失或 `Links/` 中没有 IME 可用文件，也按图形处理。回退资源取自该图形 `MetadataPacketPreference` 内 XMP 的 `xmpGImg:image` JPEG（约 256 px 预览）。文件名优先用 `Link` 主干，否则用 XMP `dc:title`；主干末尾的 `_N` 在匹配时去掉；输出扩展名为 `.jpg`，保留空格与中文。
 - 无原生 InDesign `Links/` 时，可用 IME 导出包 `image/` 中的 SVG：去掉文件名 `G\d+_` 前缀，按主干（大小写不敏感）对齐 IDML `Link` 主干，写入源 zip 的 `Links/{主干}.svg`。note 图标（`icon_note`、`Warning` 等）仍不输出。
 - 无 `Link`、也无 `xmpGImg:image` 的内嵌 PDF（`Contents` 以 `%PDF` / `JVBERi` 起头）用 PyMuPDF 栅格化为 JPEG。图形引用优先对齐嵌套 `PDF`/`Image` 的 `Self`，避免 Rectangle 的 Self 与 PDF 缩略图键对不上（如 Device 符号表空格）。
- 链接 URI 必须先做百分号解码（`urllib.parse.unquote`）再匹配资源；InDesign 会把名称中的空格与中文编码成 `%20`/`%xx`，不解码会导致这些图片全部漏配。
- 图题段落以 `Figure-title` 样式标识（如 `For reagent kit only:Figure-title-CN/-EN`），转换时打上 `[[FIGCAP]]` 标记，供 DITA 层包装为图。
- IDML 有序/无序列表的 `<Br/>` 是**步骤分隔符**：同一个 `Numbered list`/`Bulleted list` 段落里由 `<Br/>` 分开的多段文本代表多个步骤，必须各自输出为独立的 `1. `/`- ` 列表项，不能拼成一行。步骤之间内嵌的图标 `<Link>` 属于当前步骤，不拆分该步骤。
- 步骤列表内穿插的提示框表格、图片按其在段落中的顺序输出到所属步骤项，保证 `ol` 编号连续（`准备DNB制备混合液`、`回顾参数`、`DNB浓度不合格` 等步骤数须与源一致）。
- 源文档的列表层级（`Level n` 样式）必须保留：解析阶段在列表项行首输出 `[[LVL:n]]` 标记，DITA 阶段按层级构建嵌套 `<ul>`/`<ol>`。例如步骤下的 `Level 3` 项目符号成为该 `<li>` 内的 `<ul>`，其下 `Level 4` 编号项成为嵌套的 `<ol>`；不得把子列表压平到父级。
 - 列表项之后的说明段落、公式图必须挂在所属 `<li>` 内，并保持源文档顺序：出现在嵌套子列表之前的 `<p>`/note/图紧跟步骤正文；出现在嵌套子列表之后的说明挂在子列表后面。这些内容不能冲出整个 `<ul>` 变成兄弟节点。
 - 正文段落样式带 `Text:L<n>` / `Introductory sentence-L<n>` 时，解析阶段同样输出 `[[LVL:n]]`（即使不是列表项）。DITA 阶段把该段挂到最近一条 `level <= n` 的列表项：出现在该项子列表之前则跟在该项正文后，不得上提到最外层步骤。例如「自动生成样本编号」下的「执行如下操作：」和图「选择自动生成样本编号」留在该条 `<li>` 内。
 - `Text:L<n>` 出现在同级嵌套子列表之后时，挂到父列表项的子列表后面（父 `li` 的 trailing），不得并进最后一个子 `li`。例如 Self-test 步骤里 `If the problems still persist...` 跟在 Level 3 项目符号列表之后，仍属于该 Level 2 步骤。
 - InDesign 的 Unicode 行分隔符（U+2028）视为同一句内空格，不得把「如超过24 h，不建议使用。」拆成两行。
- 列表层级标记不得影响章节类型判定：行首带 `[[LVL:n]]` 的编号步骤仍须识别为任务（DTO）。
- 步骤内联按钮图标必须留在它所属的步骤项内：出现在列表项文本之后的 `<Link>` 图标挂到该 `<li>`；出现在最后一个步骤之后的图标，也要在 `</ol>` 关闭前挂进最后一个 `<li>`，不能落到列表之外。
- 内联图标若排在提示框（note）之前，输出顺序须保持“图标 → note”，不能因为提示框先冲刷而把图标挤到 note 之后。
- 内联按钮图标必须保持它在句中的原始位置，不能下沉到段落/列表项末尾：例如源为「点击[icon]，托盘将自动收回…」时，输出须为 `<li><p>点击<image href="…"/>，托盘将自动收回…</p></li>`，图标夹在 `点击` 与 `，` 之间。图标在解析阶段以占位符随文本一起传递，避免位置丢失。
- 段落正文中的状态图标（文件名以 `icon` 开头，如 `icon_status sequencing_1_1.ai`）按内联图片输出，段落保持为正文而不是被拆成独立的块级图片。
- 文件名以 `formula_` 开头的公式图同样按内联图标处理。
- 内联图标解析失败、占位符被去掉时，仅当左右两侧都是字母或数字才插入空格；标点（含中文标点）紧贴图标时不补空格。
- 内联小图标（非 `<fig>` 包裹、像素尺寸 ≤120×120 且自然宽度 >6 mm）统一压缩到 `width="6mm"`，高度按原始宽高比换算；`<fig>` 内的截图保持原尺寸。
  - 交叉引用（`CrossReferenceSource`）在解析阶段转成 `[[XREF:目标标题#页码]]` 标记（分隔符不用竖线，避免拆坏 markdown 表格）；页码取自 `TextVariableInstance/@ResultText`。中文源形态为 `第<页码>页“目标标题”`，英文源形态为 `<target title> on Page`。交叉引用一律空标签 `<xref href cms:title/>`，页码由 IME 生成，不得把 `第N 页“…"` 或最外层引号写进正文。标题查找折叠空白（`读长DNB` 与 `读长 DNB`）。只有标题、没有正文的容器节点映射到其后第一个真实 `.dita` 子 topic，以便可点。`图 N` / `表 N` 按 ditamap 顺序绑定到随后的 `<fig><title>` / `<table><title>`，`cms:title` 写实际图题或表题（如 `ssDNA文库所需量`、`PE测序的MGI Barcode文件`），不得保留「表 25」「图 121」。
  - 图/表交叉引用的真实题注从 IDML `Hyperlink Source` → `ParagraphDestination` 所在段落读取（如锚点「锚点 52」对应「PE测序的MGI Barcode文件」），不能只用 CrossReference 的「图 121 / 表 25」显示文本。
  - 索引标识见「索引（`indexterm`）」：`PageReference` / `ReferencedTopic` 转成正文包裹的 `<indexterm>`，不进 `prolog`。
  - 蓝色试剂名见「术语（`term`）」：字符样式 `Reagent name` / `Reagent name_EN` 输出 `<term>`。
 - 单元格内嵌套的提示框表格输出为该 `<entry>` 内的 `<note>`，不得并成一句普通正文。
  - 交叉引用的 `cms:title` 不带源文档或 IME 的章节编号（如 `9.1`），也不含页码。
  - IDML 斜体字符样式转为 `<i>`：`Cross reference` / `Cross reference-in para.-CN` 等（公式变量 `N`/`c`/`V`、书名）以及 `Subtle Emphasis`、`FontStyle="Italic"`。相邻斜体 run 合并。屏上控件样式优先于斜体。
  - IDML 上标转为 `<sup>`：字符样式 `Superscript`，或 `CharacterStyleRange` 的 `Position="Superscript"`（如商标 `TM`）。
  - `Text:Introductory sentence*` 段落输出 `<p outputclass="keep">`，IME 按源行距排版。
  - 单元格填色写入 `vf:bgcolor`（命名空间 `http://www.megalinkware.com`）：红 `C=0 M=100 Y=100 K=0` / `Warning *-RUO` / `TableStyle/Research use only` / `Single sentence-*-RUO` → `#FF0000`；灰 `Table heading-with frames-vertical` / `K≥40` 的黑灰 → `#C0C0C0`。浅灰斑马纹（`K=20`）不着色。格子 `AppliedCellStyle` 为 `$ID/[None]` 时，从表格样式的左右列区域单元格样式继承填色。带填色的单列 `Single sentence-EN-RUO` 红条保持为表格，不转成 note。表头与首列行头除外，统一按“表格规则”保持无底色。
 - 页码变量解析失败时省略“第N页”，只输出标题；不得残留 `第页“目标标题”` 这类空页码形式。
  - 源页码为 `0` 时同样省略，交叉引用保持空标签，由 IME 按目标 topic 编号生成页码。
 - 非列表正文段落里的 `<Br/>` 是段落分隔（如 `关于说明书` 的 `Text in first page` 用一个段落样式写下多段声明）：每一截输出独立 `<p>`，不能拼成一个 `<p>`。
  - `关于说明书` 若被拼成一个长 `<p>`，按声明 / 读者 / 免责 / 准确性 / 示意图 / 商标 / 版权切开，恢复多个 `<p>`。
  - `关于说明书` 版权行只保留当前年：`©2024-2026…版权所有` 改为 `©2026…版权所有`。
 - 表格单元格若使用 `Table:Bulleted list` / `Table:Numbered list` / `sentence list` 样式，单元格内由 `<Br/>` 分开的各项输出为该 `<entry>` 内的 `<ul>`/`<ol>`（版本记录的修订摘要即此结构）；`Table:Single sentence` 仍为纯文本。
 - 单元格列表中的非列表续段（如 Relative humidity 的 L2 数值说明）并入上一项，保持同一个 `[[UL]]`/`[[OL]]`，不得拆成普通正文导致 `[[/UL]]` 漏进 `uicontrol`。

## 图片规则


- 图片保留到输出包中。
- 图片不输出 `alt` 标签。
- 紧邻 note 文本的小图标图片视为 note 图标，跳过输出。
- 紧邻 note 的真实图片必须保留，只有尺寸很小（或无法读取）的图片才视为 note 图标。
  - 生物安全等标识图标（文件名含 `biological` / `biohazard` / `bio-risk`）只用于判定 `type="biological_risk"`，callout 转 `<note>` 后不输出 note 内图标。
- 出现在正文句子中的小按钮图标（如“点击界面右上角的 [按钮] 按键”）必须保留，并以内联 `<image>` 输出在句内。
 - 内联保留的判定范围：小图（尺寸不超过 220×120）所在段落同时含正文文本时内联输出；紧跟在上一句正文之后的孤立小图标也并入该句，不得拆成独立块图。
 - note 段落内的小图视为装饰，丢弃。
 - 句中图标若无法读取尺寸，只要该段同时含正文且不是 note/图题，仍按内联图标保留，不得拆成独立块图。
- 图像与图题包装为 `<fig><title>图题</title><image href="image/…"></image></fig>`；块级图只保留 `href`，与 IME 官方包一致。编号由 IME 自动生成，`<title>` 内不放 `图 N`/`Figure N`。
  - 无图题的块级截图同样包成 `<fig><image href="image/…"></image></fig>`（如「新建测序+分析任务」「生成测序+分析任务」步骤下的界面图）；句中按钮图标仍是内联 `<image>`，不包 `fig`。
  - 图片宽度沿用源尺寸：IDML 图框毫米写入 `<image width="…" height="…">`（Rectangle PathPointArray / ItemTransform）；缺图框时用 SVG 声明宽高。源为 `.ai` 时按同主干依次回退 `.svg` / `.jpg` / `.jpeg` / `.png`。
  - IDML 源图已有宽度时保持原值：不另写 `150mm`，不把超宽截图压到 `143 mm`，不强制 `icon` / `button_` 为 6 mm。
  - Word 大图（像素宽 ≥ 400）写入 `width="150mm"`，避免 IME 撑破版心。
  - SVG 若只是包了一张 data-URI 位图截图、几乎没有矢量路径，抽出 PNG/JPEG 作为 DITA `href`，避免 IME 丢图（如 Client.ini 文件位置）。
  - SVG 内若仍有 `<text>` / `<tspan>`（图内标注），即使包了一张位图也必须保留 SVG，不得抽成 JPEG 导致 Loading DNBs 等图内文字丢失。
  - 包装/设备符号表中的图标，较长边不足 15 mm 时按比例放大到 15 mm（如 Do not roll）。
  - 流程图（文件名 `flow_`）显示宽度至少 100 mm；若 SVG 画板远高于实际内容，裁掉空白画板后再按内容宽高比设定 `height`，避免把横条流程图压进 20 mm 高的方画板。
  - 表格单元格里只有 InDesign 原生矢量（Rectangle/Polygon，无 Link）时，导出为 SVG 图标写入该格，不得留下空 `<entry>`（Operation area / Status area 状态图标）。
   - 原生矢量 SVG 必须用 `PathPointType` 的 `Anchor` / `LeftDirection` / `RightDirection` 还原三次贝塞尔曲线；控制点与锚点重合时才用直线。
   - 原生矢量填色以 `Resources/Graphic.xml` 的 `ColorValue`/`Space` 为准，不得从色板名（如 `c61m0y45k0副本`、`c61m0y45k0 2`）抠 CMYK。
   - 组内 `EPSText` 没有 `PathPoint` 时，用 `PathBoundingBox` 加 `FillColor` 输出色块（如 Basecalling 内芯四色方块）。
- 同一图题段落内的多张实质图并入同一个 `<fig>`，不要拆成图题后的裸 `<image>`。
 - 图题后连续多图仍并入当前 `<fig>`；若下一张图后面紧跟另一条图题，则该图是下一图的配图，不得并入当前图。
- Word 装饰残图不输出：1 像素细条、扁长横幅，以及图题/说明句之后空段落里的小图。
 - 物化 Word 内嵌图时始终覆盖写入 `_media` 同名文件，避免沿用上次残留小图；空段图片若后续紧跟图题则保留（如 Oligo 文库片段分布图）。
- 图题识别：Word 用 `图 N`/`Figure N` 前缀；IDML 用 `Figure-title` 样式（经 `[[FIGCAP]]` 标记传递），图题无需自带编号。
- 块图后面紧跟的短说明（无 `图 N`/`Figure N` 前缀）包装为 `<fig><title>…</title>`，不要留成图下的普通 `<p>`。
- 图题后面没有紧跟图片时，回退为普通段落并保留原文编号，避免正文内容丢失。
- 输出包中的图片文件名保持源图片包（`Links/`）的原始名称，包含空格与中文；不做 `image_NNN` 重命名。参考包亦保留原始名（如 `G002708_image_loading flow cell.svg`）。
- 源文件名含括号或 `&` 时（如 `Micro Tube 0.5 mL (Empty)(本色）.svg`、`image_barcode App&CG-DB-PE.svg`）必须完整保留，并复制进输出包 `image/`。DITA `href` 只对 `&` 做一次 XML 转义（`&amp;`），不得截断括号，不得留下 `./static/uploads/..._idml_media/` 临时路径。
- 缺图时只按 Link 主干精确匹配（去 `_g99_32`、`-01`、`G\d+_` 变体后仍须同一主干）。近名文件不得顶替，例如不得用 `39.Main interface with resuming sequencing.svg` 顶 `39.Main interface with resuming sequencing-select flow cell.ai`，也不得用 `16.Scanning flow cell ID.svg` 顶 `16.Verifying the stage flatness.ai`。
- 图包没有原图、也没有 XMP JPEG 预览时，图题回落为普通 `<p>`（如「平面度自检界面」「选择需续测的载片」），转换完成后必须列出缺失源文件名、图题和所在 topic，交给用户补图后再转。
- 标识图（外箱/仪器/标签/指南，如 `label000042_ManufacturerDate`）必须用原图片包；图包没有原图时如实报缺失，不得自制替代 SVG 充当正式标识。
- 同名图片冲突时才追加 `_N` 后缀；图片管线不做压缩，保真优先。

## 表格规则

- 表格标题去掉 `Table N` 或 `表 N` 编号前缀。
- 表题编号前缀支持字母编号形式，例如 `表B-1 Barcode Primer使用规则` 去掉前缀后作为表题，不生成 topic。
- 仅有表题没有表体时，保留为普通段落，不伪造空表。
- DOCX 合并单元格按共享 `_tc` 保留真实内容，避免内容被误清空。
- Word 表头行数尊重 `w:tblHeader`：有 N 行 `tblHeader` 则前 N 行进 `<thead>`。IDML 表头行数尊重 `HeaderRowCount`：大于 0 时前 N 行进 `<thead>`。
- 源表未标记表头行（无 `tblHeader`，或 IDML `HeaderRowCount=0`）时，除纵列为表头的表外，默认第一行进 `<thead>`。
- 纵列为表头的表保持 `header_rows=0`：两列“字段名 | 值”对照表（如 `Manufacturer` / `Address`、`Name` / `Address`）；或首列向下合并且首行其余格是数据（如 `Kit type | Kit A | Cat. 1`）。
- 首列虽向下合并，但首行其余格是列名（如 `Experiment` / `Accuracy rate` / `Precision rate`）时，第一行仍进 `<thead>`，合并单元格带 `morerows`。
  - 若该首列 `RowSpan` 覆盖整张表（含表头行，如 `Performance requirement`），整表进 `<tbody>`，左侧表头格带 `morerows`，但不写灰色 `vf:bgcolor`。
- 若整张表每一行都带 `tblHeader`（常见于只有两行的推荐值表），只保留首行为 `<thead>`，其余进 `<tbody>`。
- Word `w:vMerge` / `w:gridSpan` 在解析阶段输出 `[[SPAN:c,r]]` / `[[SPANC]]`，DITA 阶段还原为 `morerows` 与 `namest`/`nameend`。
- 同一行里横向合并的 `[[SPANC]]` 只占位、不再推进列号；`namest`/`nameend` 必须落在已有 `colspec` 范围内。列号越界时 IME 打开该 topic 会报「加载文档内容失败:undefined」。
  - 超宽表输出 `<table outputclass="180 mm">`（数字与 `mm` 之间必须有空格，）：`Sequencing Parameters` 整章、`Flexible-throughput` / `Consumable Usage` / `User-supplied equipment` 等宽表章节，列数 ≥ 7（覆盖 Barcode / Appendix C–E），IDML 表题样式含 `Wide`（如 `Table-title-EN-Wide` 的套装组分表），或 IDML 表格列宽合计 ≥ 480 pt（约 169 mm，覆盖组分清单、Table 6 `User-supplied equipment, reagent and consumables`）。
  - 中文 `试剂套装组分清单` / `组分清单` 及同类组分表（含「试剂套装组分」）即使只有 6 列，也输出 `outputclass="180 mm"`。
  - 中文表题含 `清单`、`试剂盒套装`、`本章需要用到的试剂` 的表格同样输出 `outputclass="180 mm"`。
  - 中文 `测序试剂套装` 章节下的表格同样输出 `outputclass="180 mm"`。
  - 中文 `订购信息`、`有害物质` 章节下的表格同样输出 `outputclass="180 mm"`。
  - `Performing a wash` / 洗液与频率表同样输出 `outputclass="180 mm"`。
  - 表头行（`thead`）单元格一律不写 `vf:bgcolor`，也不写 `<?Pub _cellfont?>`：IME 的 PDF 导出遇到这些属性会整行丢弃表头。`版本记录` 表 `DTO041002.dita` 的无属性表头可正常导出，作为样板。
  - `HeaderRowCount=0` 默认第一行进 `<thead>` 后，必须剥掉该行的 `[[BG:]]`。
  - Word/IDML 正文单元格的浅灰斑马纹 `#EBEBEC` 不写 `vf:bgcolor`：IME 会把带填色的单元格文字渲染成白色，导致整表正文变白。正文中确有红/灰底色的单元格仍写 `vf:bgcolor`。
  - 纵列表头（`rowheader="firstcol"`）的表头行与首列同样不写底色；`#A7A9AC` / `#C0C0C0` 只用于正文中的真实填色单元格。表头左上角空单元格不填色。
  - `版本记录` 表头左上角 `white cell` 残留字（如单独一个「版本」）清空，只保留右侧「日期 / 版本 / 修订描述」。
 - `版本记录` / `Version History` 表以版本为行，列为 `版本` / `发布日期` / `修订内容摘要`。模板或源表若把版本号排成列，转换时转置。
 - 列宽合计低于 480 pt 的表保持默认宽度，例如约 392 pt（约 138 mm）的两列表、约 143 mm 的 Sequencing cycle 表。
- Word 表格跨页后重复出现的表头行，需要在转换后自动删除。
 - 全空 Word 表（分页残留）不输出；表内全空行删除，并下调被这些空行拉长的 rowspan。空表头行删掉后，下一行真实表头再进 `<thead>`。
 - 相邻且列数相同、中间没有新表题的 Word 表合并为一张（跨页拆开的试剂表）；后表若重复首行表头则丢掉该行。
- 若同一 Markdown 表中出现嵌入式 `Table N ...` 行，视为下一张表的标题并拆分为独立表格。
- 被合并单元格拆碎的英文表题片段需自动拼回完整标题。
 - 嵌入式表题行（首行整行合并且以 `表 N` / `Table N` 开头）提升为 `<table><title>` 时必须去掉 `[[SPAN:c,r]]` / `[[SPANC]]`，不得写进表题。
 - Word 正文与单元格中的 `见表N` / `如图N`（含 `如图9-1及9-2`）转为 `[[XREF:实际题注]]`，最终空 `<xref href cms:title/>`；按题注编号绑定到对应表/图，`cms:title` 写去掉编号后的真实题注。
 - `如图6-1` 被相邻加粗 run 拆开时，剥掉 `[[B]]` 后再识别交叉引用。
 - Word `详见“第N章 标题”` 转为指向该章 topic 的空 xref，`cms:title` 为去编号后的标题（如 `测序`）。

  - 单元格内嵌套的提示框（`[[NOTE:type]]…[[/NOTE]]`）必须转成 `<note>`，包括列表项里的提示；不得把 `[[NOTE:tip]]` 原文留在 `<li><p>` 中。
  - 两列“界面截图 + 说明文字”对照表（首行仅图片、次行仅说明）输出为无表头的单行两列表，单元格为带 caption 的 `<fig>`。
  - 步骤里并排的两张界面截图，以 IDML 原表为准：两列截图表输出为无表头、无填充色的单行两列表。每格须带 `<fig><title>`（如「点击停止测序」「确认停止测序」），caption 行并入格内，不得丢图题。例如「PE测序时漏加MDA混合液」步骤 1、2、6。带 `<title>` 的相邻独立 `<fig>` 不得事后收进两列表（放置载片、清洗、FAQ、自定义测序方案示例）。无图题的相邻块级截图仍可收成两列表。
  - 一对相邻块图若只有其中一张带图题（如 DNB loader 正/背面 + `Basic components`），收成无表头的单行两列表：表题用该图题，每格一张图，单元格白底 `vf:bgcolor="#FFFFFF"`。两张都带各自图题时仍保持独立 `<fig>`。
  - 图后紧跟的无表题三列零件表（表头为 `No.` / `Name` / `Description` 或 `序号` / `名称` / `说明`）是图注，并入该图 `<fig>`，IME 不得再编为 Table 1。
  - 并排两列且单元格含 `<fig>` 的表，`<entry>` 写 `valign="bottom"`，两张图底部对齐。
- 表格单元格内每个句段包在 `<p>`：`<entry><p>…</p></entry>`。空单元格保持 `<entry></entry>`。
  - IDML 单元格内的 `<Br/>` 拆成多个 `<p>`，以便 `Device` / `maintenance`、`Import` / `barcode` 在窄列中换行。
  - 向下合并的单元格里，多词屏上控件（如 `Barcode settings`）按词拆成多个 `<p><uicontrol>`，IME 才能换行。
  - 法规编号与法规名称分两个 `<p>`（`IEC 61326-1:2020` 与标准全称）；列表项同样：`<li><p>编号</p><p>名称</p></li>`。短括号续写（如 `(no condensation)`）仍并入同一列表项。
  - 法规编号匹配区分大小写（`IEC`/`ISO`/`EN`/`GB`），不得把 `Ensure that` 拆成法规。独立成段的四位年份（如 `2019`）并入编号同一 `<p>`：`IEC 61010-2-010 2019`。
- 单元格内列表同样每个 `<li>` 包 `<p>`。
- 正文每个句段各自一个 `<p>`，含 note 内文字。
 - IDML 表格列宽取自 `Column/@SingleColumnWidth`，按列宽占比写成 `<colspec colwidth="0.30*"/>` 这类相对宽度（各列之和为 `1.00*`）。解析阶段用 `[[COLW:0.30*,0.70*]]` 传递。缺少列宽时仍用 `1.00*`。提示框表格不写 colwidth。
  - 性能结果表（表题含 `Test results of genetic sequencer`）输出 `rowheader="firstcol"`，最左列按行表头识别。
 - Word 表格列宽取自 `w:tblGrid/w:gridCol/@w:w`，同样写成相对 `colspec colwidth`。无顶列表头且首列向下合并时，表头在左列，输出 `rowheader="firstcol"`（如客户自备物料清单的「仪器 / 试剂 / 耗材」列）。
  - Word 表头列填充色与表头行同色时，也输出 `rowheader="firstcol"`；首列表头格可为白或空。Technical specifications 这类首列为数据色的表不加。

## 验收口径

- 标题数量与结构和源 Word 对齐。
- 图片按有效内容去重后不丢失。
- note 图标图片不计入图片丢失。
- 表格标题、图片标题、列表、note 转换结果都应通过自动校验。
- 内容完整性：源文档全部段落必须出现在输出 DITA 中（用“源段落 → 输出全文”归一化比对，缺失数应为 0）。
 - 结构合法性：输出的每个 `.dita` / `.ditamap` 必须可解析，ditamap 中所有 `href` 必须可达。
  - 每次转换完成后必须做一轮与原文核对：按本文件逐条检查模板复用、标题树、列表、note、uicontrol、term、indexterm、图题/表题、图片和扉页；先跑单测与 `verify_word_to_dita_package.py`，再人工对照源 Word/IDML 与输出 DITA，把违规项按严重程度列出后再交给用户。

## Markdown 源解析规则

- 原生 `.md` / `.markdown` 先归一成与 Word/IDML 相同的中间标记，再走同一套 DITA 生成逻辑。
- ATX（`#` 到 `######`）与 Setext（`===` / `---`）标题都生成 topic；层级与源标题一致。
- 无标题文档输出为单个 topic，标题为 `文档`；第一个标题之前的引言单独输出为 `正文` topic。
- YAML front matter 的 `title` 在无标题或仅有引言时作为 topic 标题。
- `**加粗**` 转为 `<b>`；`*斜体*` 转为 `<i>`。行内代码不用 `<codeph>`；`.fq.gz`、`.arc` 这类格式名转为 `<i>`，其余行内代码输出为普通文本。
- `[文本](url)` 转为 `<xref>`；`http://` / `https://` 链接带 `scope="external" format="html"`。
- 围栏代码块（` ``` ` / `~~~`）转为 `<codeblock xml:space="preserve">`，语言写入 `outputclass`。
- 引用行去掉 `>` 后按正文处理；`注意` / `Note:` / `警告` / `Warning` 等标签仍按 Note 规则输出。
- 缩进列表按缩进层级构建嵌套 `<ul>` / `<ol>`，不得把子列表冲出父步骤。
- 单独一行的 `---` / `***` / `___` 视为分隔线，不输出段落。
- 围栏代码块内部的加粗、链接和引用标记保持原文，不做二次转换。
 - 正文中的 `Section 3.2` / `3.2 节` 转为指向该编号标题对应 topic 的 `<xref>`；其后的 step / 第 N 点保持原文。
 - 英文快速操作指南中，章容器标题 `Frequently asked questions & support` 保持不变，其下 chapterTopic 的可见标题改为 `Frequently asked questions & solutions`。

## 当前批量转换基线

- 当前稳定基线输出包：`当前工作区/alphaCube_BioXpert_Product_Manual_EN_dita.zip`（源 `alphaCube_BioXpert_Product_Manual_EN.docx`，参考包 `参考包-PM021493_T7+ UM_English_RUO_V1.0_en-US.zip`）。
- 当前基线规模：30 个 topic、139 个 zip 条目、107 张图片（54 张被引用，0 缺失）。
- 当前核心实现文件：`当前工作区/backend/app/api/convert.py`
- 当前包级验收脚本：`当前工作区/backend/tools/verify_word_to_dita_package.py`

## 规则维护约定

- 本文件是 Word/WPS 与 IDML 转 DITA 转换规则的唯一基线，新增或调整转换规则时先更新本文件，再落实现与测试。
- 转换实现的回归测试见 `当前工作区/backend/tests/test_convert_dita_generation.py`；修改规则后必须同步补充/更新用例。
- 每次批量转换完成后，先跑单测与包级验收，再交给用户做平台侧导入验证。
 - 包级验收通过仍须做原文核对；不得只交 zip、不对照源文档和本规则。

原生 Markdown（`.md` / `.markdown`）转 DITA 共用同一套 Note、列表、表格、图片与验收规则；Markdown 特有语法写在“Markdown 源解析规则”小节。
 - 本文件是 Word/WPS、IDML 与 Markdown 转 DITA 转换规则的唯一基线，新增或调整转换规则时先更新本文件，再落实现与测试。
 - 原生 Markdown 的 `**加粗**` 即使出现在英文步骤列表中也转为 `<b>`，不按 Word 英文屏上控件处理。
 - `<frontmatter>` 内顺序为：封面（Cover）、`关于说明书` 或源文档中的 `关于指南`、`版本记录`，以及源文档中的 `About the sequencing set`；这些 topic 与封面平级，排在封面之后，不嵌套在封面下。源文档有 `关于指南` 时，用它替换参考包中的 `关于说明书`，不保留参考包里另一本产品的关于说明书正文。

## IME 导入经验（H-020-000876）

- IDML 端到端必须用合并包：独立 `.idml` 不含 `Links/`，需与同级 `Links/`（或 SVG 图包按主干写入的 `Links/{idml主干}.svg`）打成一个 zip/idml 再转。流水线会删除它处理的 `.idml` 副本，源文件用拷贝，勿把 seed 路径直接交给 pipeline。
 - 手工改 IME 导出包后重打包，见「IME 包改写注意事项」：从原 zip 拷贝未改条目，只替换改过的 `.dita`，避免中文图片文件名乱码导致「解析xml文件失败！」。
- 改完 `backend/app/api/convert.py` 后必须重启后端（uvicorn 无 `--reload`），再用 API 重转。
- IME 交叉引用金标准（参考包 `PM021493_T7+ UM_English_RUO_V1.0_en-US`）：空元素 `<xref id="xre…" href="文件.dita#topic根id/标题id" cms:title="…"/>`。例：`DTO020709.dita#topic-DTO001483/tit2aadd89e`。文件名可以是 `cms:number`，与 topic 的 `id` / `cms:keys` 不同。
- 章/节 xref 指向目标 topic 的 title：`DTO041064.dita#topic-DTO041064/title_DTO041064`。图/表 xref 指向题注 title id：`DTO041157.dita#topic-DTO041157/tit3d5c85fb`。不得只指向含多图的 topic 文件。
- 转换时写完整绑定，导入后即可点选。不得写 `keyref`：IME 发布 PDF 会报 `keyRef链接失效`，错误数据是当时写入的 topic 编号。
- `<table>` / `<fig>` / 题注 `<title>` / fig 内 `<image>` / `<xref>` 必须带 IME 原生 id：三字母前缀 + 8 位十六进制（`tab` / `fig` / `tit` / `ima` / `xre`）。封面已有 id 保持原值。IME 按 topic 编号搜索后再展开 table/title、fig/title；没有 id 时搜索树只剩 topic/title/body，父级「制备DNB」看不到叶子里的表。
- 图/表 xref 的 `cms:title` 用 ParagraphDestination 段落的真实题注（如 `PE测序的MGI Barcode文件`），不得把「表 25」「图 121」或 `第N 页“…"` 写进正文。
- 验收：包内全部 `<xref>` 的 href 含 `#` 且 fragment 含 `/`，目标文件与 `id` 必须能对上；`keyref=` 计数为 0。导入 IME 后发布一次 PDF，确认无 `keyRef链接失效`。
- 缺图清单按「源文件名 + 图题 + topic」交给用户补图后再转。
 - 源 Word 未套标题样式时，仍识别大纲标题：`第N章 标题`、`附录A 标题`、`3.1 实验前准备`、`5. 连接产物回收`、`5.模板转换`，以及拉丁词后接中文的小节如 `6.2 cDNA扩增操作流程`。
 - Word 源里带 `图 N`/`Figure N` 前缀的图题，即使抽不到配图，仍输出 `<fig><title>` 并去掉编号，方便 IME 自动补序号；缺图在验收中列出。IDML 无源文件的 `[[FIGCAP]]` 图题仍回落为普通 `<p>`。
 - 标题不保留手工编号：`第一章`、`2.1`、`3.1.1`、`附录A`、`B-1`、`5.模板转换`、`6.2 cDNA扩增操作流程`、`8. rRNA去除试剂准备` 等前缀在转换时去掉，编号由 IME 样式自动生成。
