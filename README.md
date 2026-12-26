# MediaDedup

MediaDedup 是一个完全本地运行的图片和视频智能查重系统，面向约十万文件、数百 GB 媒体库设计。后端负责扫描、特征提取、候选召回、匹配、SQLite 数据和文件操作；前端同时提供 Web 页面与轻量 Windows GUI。

## 重要特性

- 完全离线分析，不调用云端识别、遥测或第三方媒体 API。
- 支持 Windows、Linux、macOS 后端，以及群晖 DSM/Docker 部署。
- 支持本机磁盘、移动硬盘和后端已经挂载的 SMB/NFS/NAS 目录。
- SQLite WAL、前向数据库迁移、单写入队列和小批量提交。
- 项目全量扫描、相对项目增量查重和项目增量入库。
- 浏览器和 Windows 客户端可临时上传本机图片、视频或文件夹，与项目比对或检查所选文件之间的重复。服务器逐个清理临时副本，保留本机原件。
- 项目使用“当前根地址 + 项目内相对路径”定位文件，整体移动项目后只需重新绑定地址，不需要重建媒体 ID、特征或重复结果。
- 多个媒体/增量根目录独立探测；单个根目录失效、超时或无权限不会阻止使用其它可用根目录，并可在设置页单独移除。
- 图片重压缩、缩放、格式转换、调色、裁剪、边框、水印和局部变形识别。
- 视频重编码、分辨率变化、首尾增删、轻微变速和长视频片段基础识别。
- 暂停、恢复、取消、失败重试、异常退出恢复和存储断连等待。
- 单文件盘点、解码或特征提取异常会写入统一“错误记录”后跳过，不会中止整个扫描。
- 默认不主动删除媒体；隔离和删除均需用户明确操作并记录审计日志。Windows 删除进入系统回收站，Linux 服务端删除为永久删除。
- 不执行全库两两比较，不持久化全库 ORB/SIFT 或视频帧图片。

## 当前架构

```text
Web 浏览器                 Windows 轻量客户端
     │ HTTP + SSE                 │ HTTP + WebView2
     └──────────────┬─────────────┘
                    ▼
            FastAPI 应用服务层
                    │
       ┌────────────┼────────────┐
       ▼            ▼            ▼
 SQLite/迁移     扫描任务系统   匹配与文件服务
       │            │            │
       └────────────┴────────────┘
                    ▼
        本机磁盘或已挂载的 NAS 媒体目录
```

- 后端是唯一读写数据库、特征、缩略图、隔离区和媒体文件的进程。
- Web 与 API 使用同一个地址，Web 页面不需要单独配置后端地址。
- Windows 客户端只保存后端 IP、端口和窗口设置，不保存媒体数据库；绿色版配置保存在客户端程序同级目录。
- Windows GUI 使用 WebView2 展示同一套 Web 界面；未安装 `pywebview` 时回退到系统浏览器。
- 页面通过 SSE 接收任务事件；概览、项目和当前重复结果在扫描期间以约 800 ms 的节流窗口合并刷新，避免逐事件重绘，同时让新结果无需手动刷新即可较快出现。低频轮询仅用于服务重启或其他客户端产生的变化。
- 服务端必须保持单实例、单 Uvicorn worker，不能让多个服务进程同时操作同一数据目录。

### 前端版本与缓存

Web 页面和 Windows GUI 中看到的界面都由当前连接的 MediaDedup 后端提供。因此，只更新 Windows 客户端 EXE、但没有更新并重启远程后端，不会得到新版页面。

- 服务端根据页面脚本、样式、插图和应用图标生成资源指纹。界面资源变化后 URL 自动变化。
- HTML、JavaScript、CSS 和图标响应均禁止缓存，避免 WebView2 或浏览器继续使用旧文件。
- Windows GUI 每次启动使用新的临时 WebView2 数据目录，关闭窗口后自动清理，不复用上一次运行的页面缓存。
- Windows GUI 设置页会显示当前连接的服务器地址和服务端版本，可测试并切换服务器。

更新后端代码后应先重启后端，再完全关闭并重新打开 Windows GUI：

```powershell
# 源码部署
run_server.bat
run_client.bat

# Docker 部署
docker compose up -d --build
```

如果 GUI 与普通浏览器显示仍不一致，请先核对两者访问的是同一 IP 和端口。源码客户端需要重新运行 `run_client.bat`。如果更新涉及 Windows 原生功能，请下载新版 ZIP，完整解压并沿用原来的 `client.toml`。

## 数据目录与媒体目录

MediaDedup 将应用数据与媒体文件严格分开。

```text
DATA_ROOT/
├─ database/mediadedup.db
├─ thumbnails/
├─ logs/
├─ temp/
├─ backups/
├─ locks/
├─ quarantine/
└─ config.toml
```

应用数据目录保存 SQLite、特征、项目、结果、缩略图和日志，应位于后端本地磁盘或可靠块存储。不要把 SQLite 数据目录放在普通 SMB/NFS 共享上。

媒体目录只保存用户的图片和视频，可以是：

- Windows 本地目录，例如 `D:\Media`；
- Windows 映射盘，例如 `Z:\Media`；
- Windows UNC 共享，例如 `\\nas\share\Media`；
- Linux/macOS 挂载目录，例如 `/mnt/nas/media`；
- Docker 容器目录，例如 `/media`。

设置页可以验证和迁移应用数据目录。迁移会使用 SQLite 在线备份、完整性检查和原子切换；旧目录默认保留，迁移完成后需要重启后端。

## 路径模型与 Windows 路径映射

项目采用两层路径模型：

- `scan_project.path` 保存后端当前能够访问的项目绝对根地址；
- 项目成员在 `scan_project_media` 中以项目内相对路径作为权威位置；
- 预览、缩略图、重复详情、文件定位和文件操作均在使用时通过“当前项目根地址 + 相对路径”解析；
- `media_item.path` 仅作为非项目文件、一次性增量来源和旧数据兼容缓存，项目业务不依赖它作为权威地址。

因此，把项目目录整体移动且保持内部目录结构不变后，只需修改项目地址。该操作只更新一条项目记录，耗时不会随项目文件数量增长，也不会逐条改写媒体、特征和重复结果。活动、暂停或等待存储的任务存在时禁止修改地址；应用只重新绑定记录，不负责移动磁盘文件。

项目相对路径禁止绝对形式和 `..` 越界。扫描按“项目 ID + 规范化相对路径”复用媒体，项目移动后不会把全部文件当作新增。浏览器电脑上的路径不会直接写入数据库。

例如 Docker 将宿主机目录映射为：

```text
D:\Media                 → /media
D:\Incoming              → /incoming
D:\MediaDedupData        → /var/lib/mediadedup
```

项目根地址保存 `/media/...`，成员保存相对于该根地址的路径。因此重建容器时可以保持容器内挂载点不变；挂载点改变时，也可以通过“修改项目地址”重新绑定。

“设置 → Windows 路径映射”用于把后端根目录转换为 Windows 客户端可访问的路径：

```text
/media     → Z:\
/incoming  → Y:\
```

映射目标也可以填写完整 UNC，例如 `\\192.168.1.20\Media`。Windows GUI 会据此使用资源管理器定位文件；普通浏览器会尝试打开 `file://` 目录，并把路径复制到剪贴板作为浏览器拦截时的兜底。

如果后端本身运行在 Windows，并且数据库历史路径使用 UNC、当前设置使用映射盘，程序会尝试识别 Windows 映射盘对应的共享根目录。

如果没有配置映射，但服务端保存的原路径本身已经是 Windows 绝对路径（例如 `C:\Media\a.jpg`、`Z:\Media\a.jpg` 或 UNC 路径），Windows GUI 会直接使用原路径。只有 Docker/Linux 路径（例如 `/media/a.jpg`）无法被 Windows 直接访问时，才必须配置路径映射。

### 根目录状态与移除

设置页会并发、限时探测每一个项目媒体根目录和增量查重根目录，并分别显示 `exists`、`readable`、`storage_state`、`error` 和 `latency_ms`。不可用项只禁用自身；只要仍有任意可用的项目媒体根目录，就可以继续浏览和新建项目。

每个根目录都有独立“移除”按钮，失效目录同样可以移除。移除配置不会删除已有项目、数据库媒体或磁盘文件；只有该路径不再被任何配置范围引用时，程序才会清理对应的 Windows 路径映射。

## 核心工作流

### 1. 扫描项目

1. 在设置页配置一个或多个“项目媒体根目录”。
2. 新建项目并通过服务端目录浏览器选择项目目录。
3. 启动全量扫描。
4. 页面显示项目、任务状态、当前阶段、当前文件、精确进度和预计剩余时间。

扫描运行期间，“进度与预估时间”显示当前任务的处理数量和总数；任务结束后改为显示项目当前有效入库文件总数，不会继续显示最近一次小批量追加任务的 `4 / 4` 等局部进度。

项目支持：

- 自定义名称和重命名；
- 修改项目地址，重新绑定移动后的项目根目录；
- 排除一个或多个文件、文件夹，并管理已有排除项；
- 给项目追加已经手动放入项目目录的文件或文件夹；
- 从项目中选择文件或文件夹，按服务端平台删除策略处理并同步清除媒体库记录；
- 删除项目数据库记录，不删除原始媒体文件。

删除项目会清理只属于该项目且不再被任何项目或增量批次引用的数据库媒体记录，但不会删除磁盘文件。删除最后一个项目时也会清理历史遗留的无归属数据库记录；概览只统计仍属于有效项目的媒体和待处理数量，不会显示孤立残留。

项目追加操作会验证所选真实路径必须位于项目根目录内；项目外路径、符号链接逃逸、离线项目或不存在路径不会写入数据库。

“追加入库”的当前处理规则：

- 新文件或发生变化的文件会提取特征、执行项目内查重、保存结果并刷新项目统计；
- 已经属于项目且路径、大小、纳秒修改时间等均未变化的文件会直接复用已有信息和特征，不重复解码；
- 文件以前被其它任务分析过、但尚未属于当前项目时，会建立项目关联，并进行一次项目范围的查重，确保结果正确归入该项目；
- 选择整个文件夹属于纯追加扫描，不会把项目中未选择的其它既有文件标记为不可用；
- 追加结果和取消排除后的扫描结果只归入“项目结果”，不会显示为一次性增量查重任务。

数据库内部使用统一的 `media_item` 媒体记录表保存所有扫描过的路径、元数据、签名和特征，再通过项目关联表区分其所属项目。README 中提到的“全局媒体库”仅指这一内部复用层，不是额外的磁盘目录或需要用户管理的项目，也不会复制原媒体文件。

### 2. 增量查重

#### 本地上传

1. 在“概览”选择文件或文件夹，也可以进入“增量查重 → 本地上传”。桌面浏览器支持拖放。手机底部的“查重”直接打开查重页，“更多”里有隔离区、错误记录与设置。浏览器不支持整夹选择时可以多选文件。
2. 选择已扫描的目标项目，或选择“仅在所选文件中查重”。单个文件需要一个可比对的项目。选择多个文件时，还可以同时检查它们之间的重复，包括同一个文件夹下的文件。
3. 核对文件列表和服务器地址，点击“开始查重”才会传输文件。本地上传不使用增量根目录。文件夹会递归展开，浏览器保留相对路径以区分同名文件。空文件、不支持的扩展名和过大的文件会被跳过，单个解码失败不会中断后续检查。
4. 点击结果可对照预览，也可筛选未发现重复的文件或失败项。切换到清晰预览后，图片可以拖动滑块叠图比较，视频可以同步播放或跳到匹配片段。预览格式取决于浏览器的解码支持。
5. **结果只保留在本次页面中，刷新或关闭前可导出 CSV**。查重时可切换站内页面，请保持浏览器页面打开。查完点“调整选择”可以保留文件列表，换一个项目再查。

Windows 客户端导出 CSV 时由系统弹出另存为窗口。旧版 EXE 默认拦截下载，页面会询问是否将本次结果复制到剪贴板。要直接保存文件，请更新客户端或使用浏览器。

上传只发往当前连接的 MediaDedup 服务器。浏览器按顺序发送单个媒体的内容、序号和扩展名，不会发送本机目录或原文件名。服务端在 `DATA_ROOT/temp/` 独占创建随机命名的 `.upload` 文件，每个文件处理成功、失败或中断后均清理该副本。正在解码时取消，会在当前操作返回后清理。若文件暂时被占用，服务端会重试并提示清理异常。单实例后端重新启动时也会检查本应用遗留的上传副本。不会调用回收站、隔离或媒体删除接口。

项目比对只读现有索引，上传文件、特征、缩略图和判定不写入项目数据库或增量批次。内部比对仅在内存中保留当前批次的特征，并在最后一个文件结束、取消或空闲超时后释放。内部比对使用完整哈希和图片感知特征或视频帧序列，已清理的图片不会再做需要原图的局部特征验证。清晰预览通过当前页面所持有的本地文件和已有项目媒体提供。

每次最多 10,000 个媒体文件，单张图片最多 128 MiB、8,000 万像素，单个视频最多 8 GiB。每个文件在项目和所选文件两个范围内分别使用匹配配置的候选上限，默认图片 60 个、视频 40 个，优先检查快速签名相同的文件。大量副本可能不会列出所有两两组合，匹配结果达到上限时页面和 CSV 会提示。

使用仓库的 Docker Compose 部署时仍需按下文配置已有的目录挂载，上传的临时文件只使用应用数据盘。反向代理的请求体限制与超时也要能容纳单个文件的上传和分析。若代理启用了请求体缓存，请按实际部署检查其临时目录与清理策略。

#### 服务器目录

先在设置页配置“增量查重根目录”，把待检查的外部文件放入该目录，再在“增量查重 → 服务器目录”浏览选择一个或多个文件、文件夹。

- 服务器目录查重的候选仅来自目标项目。结果保存在独立的一次性增量批次中，外部文件不会因此加入项目。
- 项目增量入库不属于一次性增量查重。用户先手动把文件放入项目目录，再到“扫描项目”页面使用“追加入库”。
- “追加入库”在浏览选择后会再次显示数量和路径摘要；只有确认立即扫描后才创建任务、提取或复用特征、执行项目内查重并入库。取消确认不会修改数据库。
- 取消项目排除项同样采用“确认并立即扫描”的工作流；拒绝确认时保留原排除规则，确认后只扫描真正重新纳入范围的内容。

输入列表可以移除选中项或一键清空。新增或变化文件才提取特征；未变化文件复用现有数据。

### 3. 重复组

- 按扫描时间倒序显示，设置中的相似度阈值控制历史显示和新结果保存；`exact` 始终显示。
- 支持原始列表和按文件 A/B 父目录聚合展示。
- 聚合组可以单击或双击展开、收起；勾选聚合组会选择组内全部具体记录。
- 当前预览条目有独立高亮，与批量勾选状态分开。
- 同时显示 A/B 图片或视频预览；默认可模糊，支持清晰、隐藏和自适应完整画面。
- 支持图片重叠滑块和双视频同步对比、匹配区间跳转、时间轴。
- 支持复制路径、打开文件、分别或同时定位 A/B 所在文件夹。
- Windows 客户端定位含空格、括号或中文的路径时会安全引用参数；原文件已移动时自动打开最近仍可访问的父文件夹。
- 支持批量删除选中记录对应的文件 A 或文件 B 并级联清库；Windows 进入回收站，Linux 永久删除。
- 支持标记不是重复并忽略、清除选中判定或清空全部判定；清理判定不会删除媒体文件。
- 结果分为“项目结果”和“一次性增量查重任务”。项目结果汇总同一项目历次全量扫描、项目新增和取消排除扫描；一次性增量结果按批次隔离。
- 每个范围显示准确总数。原始条目和文件夹聚合均使用稳定游标分页：首次最多加载 1000 条，接近底部时继续加载后续批次，不是只展示前 1000 条。
- 分页使用同一浏览快照，避免扫描期间列表跳动；任务结束后若当前范围总数变化，页面会重建分页并显示最新结果。列表采用浏览器内容虚拟化，已勾选记录不会因滚动离开屏幕而丢失。
- 文件夹聚合由服务端完成；展开一个聚合组后，组内条目也会独立分页。加载失败不会清空已经加载的结果，并提供重试按钮。
- 新数据库只显示具有项目或一次性增量批次归属的结果。迁移不会猜测或回填旧的无归属判定；升级前遗留数据可按需清理。
- 迁移 011 会清理由旧版本误写到“追加入库/取消排除批次”的增量结果关联，保留正确的项目结果、媒体记录和特征，不删除原媒体文件。
- 迁移 012 为旧项目回填相对路径并建立项目内唯一索引，保留原媒体 ID、特征、匹配结果和统计。
- 迁移 013 将旧 `scan_error` 迁移到统一错误记录；旧表保留兼容但不再新增。
- 迁移 014 清理旧扫描器曾错误入库的“不支持文件”记录，不删除磁盘文件。

### 4. 隔离区与错误记录

- 隔离区保存原路径、隔离路径、时间和状态，路径冲突时安全恢复。
- 所有隔离、恢复、回收站和永久删除操作写入审计日志。
- “错误记录”统一展示扫描、后台任务、文件操作、项目管理、存储配置和系统错误，并保存操作、阶段、关联项目/任务/媒体、源与目标路径、异常类型、完整消息、异常链、意外异常堆栈、重试次数和解决状态。
- 页面支持按分类和解决状态筛选、展开完整原因、定位文件、标记已解决、删除单条及清理已解决记录；只有可重试的扫描错误显示重试能力。
- 文件操作失败会与 `file_audit_log` 审计记录在同一事务内写入统一错误记录；成功审计仍保留在隔离区页面。
- 用户主动取消、普通输入校验提示和只读查询的预期 404 不会写入错误记录。
- 损坏文件、异常元数据及单文件盘点、特征提取或匹配失败作为文件级错误处理，不会中止整个项目扫描。任务级意外终止会保留真实进度和最后处理路径。

### 5. 扫描文件与异常元数据

- 只枚举受支持的图片、动图和视频扩展名；可执行文件、文本文件等非媒体文件会直接跳过。
- 目录不可读、文件消失、损坏媒体及单文件数据库写入异常会记录后继续扫描其它文件。
- 文件大小、修改时间和创建时间在写入 SQLite 前会限制到有符号 64 位整数范围，避免 NAS 或异常文件时间导致整个任务失败。
- 超过上限的时间会稳定保存为 `9223372036854775807`，低于下限的时间保存为 `-9223372036854775808`。这些值不会还原成真实时间；如果文件大小不变且两次修改时间都位于同一越界方向，单靠“大小 + 修改时间”可能无法识别其内容变化。
- 扫描错误中的项目文件持久化为相对路径，展示和定位时结合项目当前根地址解析，所以项目移动后错误记录仍可定位。

## 任务状态与存储断连

主要任务状态流转：

```text
queued → running ───────────────→ completed
            │                         
            ├→ paused → running
            ├→ waiting_for_storage → retrying → running
            ├→ cancelling → cancelled
            └→ failed
```

- 暂停任务会持久保存任务 ID、阶段、累计进度和文件级队列。
- 关闭后端后重新启动，可以继续恢复暂停任务，不重新处理已经完成的文件。
- 盘点阶段中断时可能重新枚举目录，但未变化且已经完成特征的文件会跳过。
- 取消、完成和失败是终态，不能误恢复；项目删除会检查并校正历史遗留的矛盾状态。
- 项目离线不会立即把其中全部媒体标记为删除。

扫描期间 NAS 未解锁、未挂载、断网、读取超时或挂载失效时，任务进入 `waiting_for_storage` / `retrying`，使用指数退避。连接恢复后继续；超过设置中的最长等待时间后转为暂停，不会把所有剩余文件批量记为失败。

健康接口 `GET /api/v1/health` 返回：

- `media_root_configured`
- `media_root_exists`
- `media_root_readable`
- `database_writable`
- `free_disk_space`
- `current_task`
- `server_version`
- `schema_version`
- `feature_version`

## 查重算法

### 文件签名

- 快速签名使用文件大小及头部、中部、尾部各最多 1 MiB 的 BLAKE2b。
- 完整 SHA-256 仅用于小文件、快速签名冲突或需要确认精确重复时，采用流式读取。

### 图片

- EXIF 方向修正、透明背景合成、统一 RGB 和低分辨率标准化。
- pHash、dHash、aHash、宽高比、紧凑 HSV 直方图和黑白边特征。
- 感知哈希分段倒排桶召回，不遍历全库图片。
- 默认平衡档最多召回 60 个轻量候选，只对排名靠前的 20 个候选临时执行 ORB。
- ORB 使用 KNN 比率测试和 RANSAC，并验证内点凸包覆盖率、横纵跨度、`4×4` 网格分布、重叠区域及主体灰度/边缘结构。
- 集中在角落的相同水印不会仅凭高内点率直接判为同源图片。
- ORB 描述子仅在当前候选验证期间存在，不写入特征库。

图片结果等级包括 `exact`、`same_source`、`possible_edit` 和 `visually_similar`。

### 视频

- ffprobe 提取时长、分辨率、帧率、码率、编码、音频流和旋转信息。
- 默认使用“极度精简”均匀采样：

| 视频时长 | 最大抽帧数 |
|---|---:|
| 小于 30 秒 | `min(8, max(2, int(秒数)+1))` |
| 30 秒至 5 分钟 | 12 |
| 5 至 30 分钟 | 16 |
| 超过 30 分钟 | 24 |

- 默认关闭全视频场景变化扫描，总帧数硬上限为 24。
- 保存时间戳、全帧/中心裁剪感知哈希和颜色特征的紧凑 BLOB，不保存抽样帧图片。
- 先按快速签名、时长、宽高比、代表帧桶和命中数召回有限候选，再执行有界单调时间序列对齐。
- 对齐保持时间顺序，最多计算 20,000 个单元，输出双方匹配区间、覆盖率、时间缩放和平均帧相似度。
- 旧版本较高帧数的视频特征无需强制重建，仍可与新特征匹配。

极度精简采样会降低很短片段或剧烈剪辑视频的召回能力，这是当前性能优先的明确取舍。

## 默认配置

主要默认值位于 `config.example.toml`：

| 配置 | 默认值 |
|---|---:|
| 图片并发 | 4 |
| 视频并发 | 1 |
| 数据库批量提交 | 32 |
| 相似度显示/保存阈值 | 80% |
| 检测同一直接父目录文件 | 否 |
| 默认预览 | 模糊 |
| 缩略图缓存 | 512 MiB |
| 图片候选 / ORB 候选 | 60 / 20 |
| 视频候选 | 40 |
| 视频最大抽帧 | 24 |
| 场景变化扫描 | 关闭 |
| 存储最长等待 | 1800 秒 |

设置页可以调整媒体根目录、增量根目录、Windows 路径映射、相似度阈值、同目录比较、预览模糊、图片/视频并发、缓存上限和存储等待时间。

“清除所有应用数据”会清除数据库、项目、特征、结果、缩略图、日志和配置，然后要求重启；不会删除媒体根目录中的原文件。隔离区仍有文件时会拒绝执行。

## 安装与启动

### Windows 后端与 GUI

要求：

- Python 3.11 或更高版本；
- FFmpeg/ffprobe 在 `PATH`。

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,windows-client]"
```

启动后端：

```powershell
run_server.bat
# 或
python -m mediadedup.api.server --host 127.0.0.1 --port 8765
```

启动 Windows GUI：

```powershell
run_client.bat
# 连接另一台后端
python -m mediadedup.windows_client --server http://127.0.0.1:8765
```

Windows 客户端采用绿色便携配置：

```text
源码运行：MediaDedup\client.toml（与 run_client.bat 同级）
打包运行：MediaDedupClient.exe 同目录\client.toml
```

客户端不会再向 `%LOCALAPPDATA%` 写入连接设置。旧版本位于 `%LOCALAPPDATA%\MediaDedup Client\client.toml` 的配置不会再被读取，可以安全删除。`client.toml` 只包含当前/最近服务器、窗口尺寸和 WebView 选项，不包含媒体库、数据库或缩略图。

如需显式指定其他便携位置，可以在启动前设置 `MEDIADEDUP_CLIENT_CONFIG`；该显式路径的优先级最高。

### Linux、群晖 SSH 与 macOS

要求 Python 3.11+ 和 FFmpeg。Linux 示例：

```bash
sudo apt install python3 python3-venv ffmpeg
chmod +x setup.sh run_server.sh
./setup.sh
./run_server.sh
```

首次交互启动会询问应用数据目录和媒体根目录。无交互部署：

```bash
MEDIADEDUP_DATA_DIR=/srv/mediadedup/data \
MEDIADEDUP_MEDIA_ROOTS=/mnt/nas/media \
MEDIADEDUP_INCREMENTAL_ROOTS=/mnt/nas/incoming \
MEDIADEDUP_HOST=0.0.0.0 \
MEDIADEDUP_PORT=8765 \
./run_server.sh
```

多个根目录使用 `|` 分隔：

```bash
MEDIADEDUP_MEDIA_ROOTS='/mnt/nas/photos|/mnt/nas/videos' ./run_server.sh
```

也可以直接启动：

```bash
python3 -m mediadedup.api.server \
  --data-root /srv/mediadedup/data \
  --media-root /mnt/nas/media \
  --incremental-root /mnt/nas/incoming \
  --host 0.0.0.0 \
  --port 8765
```

然后访问 `http://服务器IP:8765`。Linux/macOS 后端不需要桌面 GUI。

### Docker Compose

群晖 DSM 7 的 Container Manager、Linux Docker Engine、Windows/macOS Docker Desktop 均可使用同一份 Compose 配置。

```bash
cp .env.example .env
```

编辑 `.env`：

```dotenv
MEDIADEDUP_LISTEN_ADDRESS=127.0.0.1
MEDIADEDUP_PORT=8765
MEDIADEDUP_DATA_PATH=/volume1/docker/mediadedup/data
MEDIADEDUP_MEDIA_PATH=/volume1/media
MEDIADEDUP_INCREMENTAL_PATH=/volume1/incoming
TZ=Asia/Shanghai
```

Windows Docker Desktop 使用正斜杠路径，例如：

```dotenv
MEDIADEDUP_DATA_PATH=D:/MediaDedupData
MEDIADEDUP_MEDIA_PATH=D:/Media
MEDIADEDUP_INCREMENTAL_PATH=D:/Incoming
```

启动：

```bash
docker compose build
docker compose up -d
docker compose ps
```

Compose 固定映射：

```text
MEDIADEDUP_DATA_PATH         → /var/lib/mediadedup
MEDIADEDUP_MEDIA_PATH        → /media
MEDIADEDUP_INCREMENTAL_PATH  → /incoming
```

容器和镜像删除不会删除这些宿主机绑定目录。不要手动删除仍包含有效隔离文件的数据目录；清理应用数据应使用设置页提供的安全入口。

常用命令：

```bash
docker compose logs -f --tail=200 server
docker compose restart server
docker compose stop
docker compose down
```

容器内根文件系统是只读的，应用数据、媒体、增量目录和 `/tmp` 通过挂载单独提供。媒体挂载当前为可写，以支持隔离和用户确认的删除操作；只扫描部署可以在 `compose.yaml` 中把媒体挂载改为只读。

### 群晖 DSM 注意事项

1. 在套件中心安装 Container Manager。
2. 把源码放到例如 `/volume1/docker/mediadedup/app`。
3. 创建 `/volume1/docker/mediadedup/data` 并设置权限。
4. 在 `.env` 中填写 `/volume1/...` 宿主机路径。
5. 在 Container Manager 中使用仓库的 `compose.yaml` 创建项目。
6. Web 中的新项目路径使用 `/media` 或 `/media/子目录`，不是 `/volume1/...`。

群晖加密共享目录必须先解锁并挂载。若容器启动时 bind mount 本身失败，应先恢复共享目录，再重启 Compose 项目。

## 网络与安全

- 正常扫描不访问互联网；首次安装或构建镜像需要下载 Python/系统依赖。
- 远程 Web 预览会在局域网内从后端传输缩略图或媒体内容到浏览器，但不会发送给第三方服务。
- 默认监听 `127.0.0.1`。局域网访问可设置 `0.0.0.0`，但当前没有完整的用户登录、TLS 和互联网级权限控制。
- 不要把端口 `8765` 直接暴露到公网；使用可信局域网、VPN，或在反向代理前增加 HTTPS 和身份认证。
- 日志默认可以记录路径；可开启隐藏路径选项。
- 默认模糊预览，可在设置中切换为清晰预览或在重复组隐藏预览。
- 缩略图按需生成，默认最大 512 MiB，可一键清理。

删除策略由实际执行文件操作的服务端平台决定：

- Windows 服务端使用 `Send2Trash`，文件进入 Windows 回收站；
- Linux/Docker/NAS 服务端直接永久删除，不再创建 `.Trash-UID` 目录；
- 扫描器会自动排除遗留的 `.Trash-UID`、`.Trash`、`#recycle` 和 `$RECYCLE.BIN`；
- Linux 永久删除前，界面会明确提示不可恢复，API 还要求显式的永久删除确认字段；
- macOS 服务端继续使用系统废纸篓。

需要可恢复能力时请优先使用 MediaDedup 隔离区。所有删除结果和失败信息都会写入审计日志。

### 项目内删除与升级

项目管理页按项目和相对路径索引定位记录，文件夹按完整目录边界匹配。缺少相对路径的旧记录会补查绝对路径。此更新沿用数据库结构 14，不需要重新扫描、调整挂载或重新下载 Windows 客户端。升级后请刷新已打开的页面或重开客户端。

提交时页面会锁定选择，服务端拒绝正在处理的同一路径和相互包含的路径。选择后若目标已消失、被替换或发生变化，请刷新并重新确认。不要在删除中途移动或替换内容。文件夹删除会处理其中的全部内容，包括尚未入库的文件。版本校验针对所选目标本身，无法冻结整个目录树。

直接调用 API 的脚本也需要传入选择时的版本。先通过 `GET /api/v1/projects/{project_id}/browse?path=...` 获取所选文件、文件夹或当前目录的 `deletion_version`。向 `POST /api/v1/projects/{project_id}/recycle-paths` 提交 `paths` 和同顺序的 `expected_versions` 数组。Linux 仍要求 `confirm_permanent: true`。缺少版本、版本不符或路径冲突会返回 HTTP 409，请重新查看目标，切勿自动重试。成功时仍同步返回 `moved_targets` 和 `deleted_media_records`。多选按目标逐个处理，遇到错误时先前已完成的操作不会回滚。

## 支持的媒体类型

图片：`.jpg`、`.jpeg`、`.png`、`.bmp`、`.webp`、`.tif`、`.tiff`、`.heic`、`.avif`。

动图：`.gif`、`.apng`。

视频：`.mp4`、`.mkv`、`.avi`、`.mov`、`.wmv`、`.webm`、`.m4v`、`.ts`、`.mts`、`.flv`。

HEIC/AVIF 的实际解码能力取决于当前 Pillow 和系统编解码支持；视频能力取决于 FFmpeg 构建包含的解码器。

## API 与健康检查

常用接口：

```text
GET  /api/v1/health/live        进程存活检查
GET  /api/v1/health             综合健康检查
GET  /api/v1/dashboard          概览统计
GET  /api/v1/upload-checks/options     本地上传支持的格式和大小限制
POST /api/v1/upload-checks             创建临时查重批次，指定 file_count、project_id 和 compare_within
POST /api/v1/upload-checks/{token}/files/{position}?extension=.jpg  按从 0 开始的序号发送单个文件的二进制内容
DELETE /api/v1/upload-checks/{token}   取消临时查重并释放该批次的索引
GET  /api/v1/projects           项目与实时扫描状态
PATCH /api/v1/projects/{project_id}/path  重新绑定项目根地址
POST /api/v1/projects/{project_id}/add-paths  扫描并登记已放入项目目录的文件
GET  /api/v1/tasks              扫描任务
GET  /api/v1/events             SSE 任务事件
GET  /api/v1/duplicates         重复结果
GET  /api/v1/duplicate-scopes  项目与增量批次结果范围及有效数量
GET  /api/v1/duplicate-results 当前范围的游标分页结果
DELETE /api/v1/duplicate-results 清理指定项目或增量批次范围的判定
GET  /api/v1/duplicate-folder-groups  服务端文件夹聚合分页
GET  /api/v1/duplicate-folder-groups/{group_key}/items  聚合组内条目分页
POST /api/v1/duplicate-folder-groups/resolve  解析一个或多个完整聚合组的记录 ID
POST /api/v1/projects/{project_id}/exclusions/remove-and-scan  原子取消排除并追加扫描
GET  /api/v1/errors             统一错误记录及分类、状态、项目、任务筛选
PATCH /api/v1/errors/{error_id}/resolved  标记错误解决状态
DELETE /api/v1/errors/{error_id} 删除单条错误记录
DELETE /api/v1/errors           清理已解决错误记录
GET  /api/v1/settings           当前设置
GET  /api/v1/storage/media-roots       项目媒体根目录及逐项健康状态
GET  /api/v1/storage/incremental-roots 增量根目录及逐项健康状态
DELETE /api/v1/storage/roots           按 scope + path 幂等移除根目录
GET  /docs                      FastAPI 交互式文档
GET  /openapi.json              OpenAPI 定义
```

项目扫描由后端线程执行，启动扫描的 HTTP 请求会快速返回任务信息。临时上传接口使用 `application/octet-stream`，逐个文件返回查重结果和 `cleaned` 标志。上传接收连续 90 秒无数据会中断，闲置超过 15 分钟的内存批次会被回收。

## 测试

```powershell
python -m pytest
python scripts\generate_test_media.py test-media
```

Linux/macOS：

```bash
python3 -m pytest
python3 scripts/generate_test_media.py test-media
```

测试覆盖精确副本、重压缩、缩放、格式转换、裁剪、水印、边框、旋转、同主体不同画面反例、中文和空格路径、损坏媒体、扫描中文件消失、非媒体文件、超范围时间戳、离线根目录隔离与移除、项目相对路径回填与地址迁移、孤立媒体清理、统一错误迁移、连续多批项目追加、追加特征复用与项目结果归属、任务状态与恢复、未变化跳过、视频重编码/缩放/首尾增删/片段/轻微变速/竖屏裁剪、十万条模拟记录的有界候选查询和数据库迁移。临时上传测试还覆盖只读项目比对、同名文件、重压缩、视频、断传、取消、异常清理重试和重启后的残留清理。

## Windows 客户端下载

从网页侧栏或手机的“更多”中打开“Windows 客户端”，也可以直接[下载 Windows x64 绿色版](https://github.com/HandsomeDong/MediaDedup/releases/latest/download/MediaDedupClient-Windows-x64.zip)。[版本记录](https://github.com/HandsomeDong/MediaDedup/releases)中提供各版本的 ZIP 和 SHA-256 校验文件。

1. 在 Windows 上将 ZIP 完整解压到可写目录，保留 `MediaDedupClient.exe` 旁的 `_internal` 文件夹。运行绿色版无需安装 Python，内嵌窗口需要 Microsoft Edge WebView2 运行时。
2. 如果希望自动连接这台服务器，请在新电脑上用浏览器打开 NAS 网页，点“下载连接配置”，将 `client.toml` 放在 EXE 旁。浏览器只把当前站点的协议、主机名和端口写入文件。也可以直接启动 EXE，在连接窗口输入服务器地址。
3. 换版本时先关闭客户端，将新版解压到新目录，再复制原来的 `client.toml` 即可保留设置和最近连接。只连接自己信任的服务器。

网页打开时无需访问 GitHub。“检查最新版本”会让浏览器向 GitHub 查询版本、日期及大小，跨站请求可能携带当前站点的 `Origin`。下载也由浏览器直连 GitHub。公开 ZIP 不含个人配置、连接历史或媒体库。NAS 无需存放 ZIP、配置 GitHub 令牌或新增 Docker 挂载。

### 自动发布与本地打包

推送到 `main` 时，[Windows client 工作流](.github/workflows/windows-client.yml)只在客户端源码、图标、构建脚本、依赖或工作流变动时运行。也可以在 GitHub Actions 中选择该工作流并在 `main` 手动运行。Windows 构建机会完整解压 ZIP，自检原生依赖、图标和版本。校验通过后另一个任务将 ZIP 和校验文件发布到 GitHub Releases。客户端版本 `0.2.N` 的 `N` 取工作流运行编号，与服务端版本独立。

发布后，[公开下载验证](.github/workflows/verify-windows-download.yml)会在另一台 Windows 构建机上匿名查询版本，使用与网页相同的直链下载 ZIP 和校验文件，核对 SHA-256 并运行解压后的 EXE 自检。此检查也可从 Actions 单独运行，不生成新版本。

页面来自连接的后端。普通网页改动只需在 NAS 更新源码并执行 `docker compose up -d --build`。仅更新客户端时，已有的网页按钮会自动指向最新发布，无需重建容器。

如需自行构建，请在安装了 64 位 Python 3.11 的 Windows 上执行以下命令。

```powershell
.\scripts\build_windows_client.bat
```

脚本使用独立的 `build\windows-venv` 环境，输出 `dist\MediaDedupClient-Windows-x64.zip` 和同名 `.sha256` 文件。本地运行不会发布到 GitHub，也不会覆盖以前解压的客户端目录。

FFmpeg 可以由用户安装并加入 `PATH`，也可以在确认许可证后随部署包提供。

## 项目结构

```text
MediaDedup/
├─ Dockerfile
├─ compose.yaml
├─ .env.example
├─ pyproject.toml
├─ config.example.toml
├─ run_server.bat
├─ run_client.bat
├─ run_server.sh
├─ setup.sh
├─ scripts/
│  ├─ build_windows_client.bat
│  ├─ generate_test_media.py
│  └─ select_python.bat
├─ src/mediadedup/
│  ├─ api/              # FastAPI 接口和请求模型
│  ├─ application/      # 前后端无关的应用服务
│  ├─ db/               # SQLite、查询和 001–014 迁移
│  ├─ domain/           # 存储与任务领域模型
│  ├─ features/         # 文件、图片、视频和局部特征
│  ├─ infrastructure/   # 数据目录、存储健康和持久化基础设施
│  ├─ matching/         # 图片/视频候选召回、对齐与推荐
│  ├─ platform/         # 文件身份与路径规范化
│  ├─ services/         # 扫描、缩略图、隔离和平台删除策略
│  ├─ ui/               # 兼容 Tk/ttk 客户端
│  ├─ web/              # Web 页面、样式、交互和统一应用图标
│  ├─ windows_client.py # Windows WebView 轻量客户端
│  └─ runtime.py        # 服务组装
└─ tests/
```

## 当前限制

- 极短片段、镜像、强特效、非线性变速、大面积遮挡或重新编排的视频仍可能漏检。
- ORB 对纯色、低纹理和严重模糊图片缺少关键点，会回退到全局感知特征。
- 重复纹理、拼接画面和大面积相同模板可能产生误判，阈值需要结合用户素材校准。
- 推荐保留是可解释的启发式评分，不代表主观审美，也不会自动删除文件。
- 普通浏览器可能阻止 `file://` 打开本地/网络目录；Windows GUI 的资源管理器桥接更可靠。
- Linux/macOS 服务端已具备运行脚本和 Docker 支持，但发布前仍建议在目标系统用真实挂载、权限和删除行为做验收。
- 当前没有完整用户认证、TLS、正式安装器、自动升级或群晖原生套件。

## 设计原则

- 不执行全库 `O(N²)` 比较。
- UI 主线程不读取或解码媒体。
- 不一次性加载完整视频，不保存解码视频或抽样帧。
- 不持久化全库 ORB、SIFT 或神经网络帧向量。
- 不自动永久删除用户文件。
- 所有数据库结构变化都通过前向迁移完成，不要求删除旧库重建。
