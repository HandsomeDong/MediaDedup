# MediaDedup

## 服务端、Web 与 Windows 客户端（阶段 0–6）

MediaDedup 现在支持前后端分离，同时保留原有 Tk 桌面程序作为兼容入口：

```text
浏览器 / Windows 轻量客户端
              │ HTTP + SSE（不上传媒体文件）
              ▼
        FastAPI 应用服务层
              │
     ┌────────┴────────┐
     ▼                 ▼
SQLite/缩略图数据根目录  图片、视频、匹配与扫描服务
（后端本地磁盘）          │
                         ▼
                 NAS / 本机媒体目录
```

- 后端是唯一读写 SQLite、特征、缩略图和媒体路径的进程。Web 与 Windows 客户端不直接访问数据库。
- Web 与 API 由同一地址提供；Web 页面无需设置后端 IP。
- Windows 客户端只在 `%LOCALAPPDATA%\MediaDedup Client\client.toml` 保存后端 IP、端口和窗口偏好。
- Windows 客户端优先使用 WebView2；未安装 `pywebview` 时自动用系统浏览器打开相同界面，不依赖 PySide6。
- 数据根目录可在 Web“设置”中检查和迁移。迁移使用 SQLite 在线备份、完整性校验和原子指针切换，旧目录默认保留，完成后需要重启后端。
- SQLite 数据目录必须位于后端本地磁盘或可靠块存储，不能放在普通 SMB/NFS 共享；媒体文件可以位于 NAS。

新数据根目录布局如下。历史便携数据目录中的 `mediadedup.db` 仍可直接读取；执行迁移后使用新布局。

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

### 启动后端与前端

开发环境首次安装：

```powershell
python -m pip install -e ".[dev]"
```

启动后端（默认仅监听本机 `127.0.0.1:8765`）：

```powershell
run_server.bat
# 或
python -m mediadedup.api.server --host 127.0.0.1 --port 8765
```

三个 Windows 启动脚本会使用同一套解释器选择规则：优先选择项目 `.venv`，
其次选择 Windows Python Launcher 注册的 Python 3.11，再尝试 Anaconda 3.11。
因此即使 PATH 中的 `python` 仍指向 Python 3.8，也不会再误用旧解释器。
也可通过 `MEDIADEDUP_PYTHON` 环境变量显式指定解释器路径。

然后打开 `http://127.0.0.1:8765`，或启动轻量 Windows 客户端：

```powershell
run_client.bat
# 首次连接远端后端时也可指定
python -m mediadedup.windows_client --server http://192.168.1.20:8765
```

若希望嵌入 WebView2 窗口，可安装可选依赖；否则系统浏览器回退始终可用：

```powershell
python -m pip install -e ".[windows-client]"
```

原 Tk 客户端仍可通过 `run_windows.bat` 或 `python -m mediadedup` 启动。

### 存储断连行为与健康检查

`GET /api/v1/health` 返回：`media_root_configured`、`media_root_exists`、
`media_root_readable`、`database_writable`、`free_disk_space`、`current_task`、
`server_version`、`schema_version` 和 `feature_version`，并附带各项目根目录状态。

扫描期间若 NAS 未挂载、网络断开、挂载失效或读取超时，任务进入
`waiting_for_storage` / `retrying`，按指数退避重试。连接恢复后从已保存进度继续；
达到 `[storage].max_wait_seconds` 后任务转为暂停，不会把全部剩余文件记为失败，
也不会因为一次根目录离线而把项目文件批量标记为不可用。权限不足作为明确配置错误处理，
普通损坏文件仍作为单文件错误记录。

当前没有执行阶段 7：仓库尚未加入 Docker、systemd、群晖套件、反向代理、TLS、自动升级或正式 NAS 部署脚本。

MediaDedup 是面向 Windows 10/11 的本地图片和视频智能查重工具。媒体内容、缩略图和特征始终留在本机；程序没有网络请求、遥测或自动删除能力。只有用户明确确认后，文件才会进入安全隔离区或 Windows 回收站。

当前桌面流程以扫描项目和增量查重为核心：项目执行全量扫描，外部新增文件可面向全库或指定项目增量查重。实现面向约十万文件规模设计：感知哈希使用多段倒排桶召回，视频先通过代表帧桶和元数据筛选候选，只有有限候选会进入帧序列对齐，不执行全库两两比较。

扫描项目可由用户自定义名称并绑定一个绝对目录。项目会持久化自身统计、最近扫描任务以及目录中的文件关联；软件启动时检查所有项目路径。如果移动到另一台电脑后原路径不存在，可重新选择路径，或仅删除项目数据库记录（绝不会删除媒体文件）。

新建项目之前，先在“设置 → 媒体根目录”中按行配置后端允许浏览的目录。新建项目窗口会展示这些根目录及其在线/可读状态，并允许逐级进入文件夹后直接选择，不再要求用户猜测路径。这里始终填写**后端可见路径**：Windows 可用 `D:\Media`、映射盘 `Z:\Media` 或 `\\nas\share`，Linux 可用 `/mnt/nas/media`，Docker 使用 `/media`。SMB/NFS 需先挂载到运行后端的系统；对 MediaDedup 而言，挂载后的目录与本地目录采用相同处理方式。目录浏览接口只能访问已配置根目录及其子目录，并会阻止 `..` 或符号链接逃逸。

“设置 → Windows 路径映射”可以为每个项目媒体根目录和增量查重根目录配置 Windows 访问路径。目标既可以是盘符（例如 `Z:\`），也可以是完整 UNC 路径（例如 `\\192.168.1.20\Media`）。使用盘符时，每台 Windows 客户端都应把共享目录映射为相同盘符。嵌入式 Windows 客户端会通过该映射在本机资源管理器中定位文件；普通 Web 浏览器也会尝试通过 `file://` 打开目录，并复制文件夹路径作为浏览器拦截时的兜底。

## 已实现能力

- SQLite WAL、前向迁移、外键、索引、单写入队列；移动磁盘根目录在线状态单独保存。
- 路径、大小、纳秒修改时间与 Windows 卷序列号/文件 ID 联合识别，支持改名和移动检测。
- 底层盘点服务收集图片、视频、动图、不支持文件和损坏文件信息；独立快速盘点入口已从桌面菜单移除。
- BLAKE2b 分段快速签名（头/中/尾各最多 1 MiB）和按需流式 SHA-256。
- 图片 EXIF 方向、透明背景、统一 RGB、pHash/dHash/aHash、宽高比、紧凑 HSV 直方图、黑白边检测。
- 仅对轻量索引召回的图片候选临时执行 ORB、KNN 比率测试与 RANSAC，输出内点、重叠和局部差异；不持久化局部描述子。
- ffprobe 视频元数据；默认极度精简均匀采样按时长最多取 8/12/16/24 帧，不执行全视频场景扫描；帧时间、全帧/中心裁剪哈希和颜色使用紧凑 BLOB 保存，不保存帧图。
- 图片/视频分段哈希桶候选召回；图片综合精排；视频有界单调序列对齐及时间缩放估计。
- 重编码、分辨率变化、首尾增删、长视频片段、轻微变速、不同帧率、黑边和竖屏中心裁剪的基础识别与时间范围记录。
- 按分辨率、清晰度/码率、帧率、音频、完整度、黑边、水印、压制和损坏状态提供保留建议，不自动处理文件。
- 全量和增量扫描、受控图片/视频并发、暂停/恢复/取消、错误记录/重试接口、异常任务恢复、未变化跳过。
- 命名扫描项目、项目路径迁移、启动路径有效性检查、项目文件在线状态和扫描统计。
- 增量查重可选择全媒体库或指定项目；项目模式只召回该项目候选，并以独立批次展示结果。
- “给项目新增文件/文件夹”支持一次选择多个文件和多个文件夹，只登记用户已手动放入项目目录的内容，严格验证真实路径并纯追加扫描，不移动文件，也不影响项目中其他文件。
- 扫描项目支持重命名，只更新项目在数据库和界面中的显示名称，不修改项目目录名、绝对路径或任何媒体文件；空名称和重名会被拒绝。
- 扫描项目可持久排除一个或多个项目内文件、文件夹，并在管理窗口中取消排除；全量扫描、项目追加扫描和任务恢复均遵守排除规则。规则按项目相对路径保存，项目重新定位后仍有效，且绝不会移动或删除被排除内容。
- 扫描任务使用明确状态流转：`running/waiting_for_storage/retrying → paused → running`，取消经过 `cancelling → cancelled`，完成、取消和失败均为终态，不能再被误暂停或恢复。暂停任务会持久保存；关闭并重启后仍通过原任务 ID 和文件级队列恢复。重启后的暂停任务也可直接取消，再安全删除项目记录。
- 启动及删除项目前会校正旧版本遗留的矛盾状态；例如阶段已经完成但任务被误写为 `paused` 时，会恢复为 `completed`，不会继续阻塞项目删除。
- 特征阶段使用持久化的文件级任务队列；恢复时沿用原任务 ID 和累计进度，只加载未完成文件，不重新枚举、解码或分析已完成媒体。盘点阶段中断时会重新盘点，但已保存特征的未变化文件仍会跳过。
- 重复组支持多选具体条目或文件夹聚合组后，批量将文件 A 或文件 B 移入系统回收站并级联清库；选中聚合组时只处理组内相应侧的重复文件，不会删除文件夹，相同文件只处理一次。
- 项目页可批量选择文件或文件夹移入 Windows 回收站；移动成功后级联清理对应媒体、特征、重复关系和项目关联并刷新统计，失败项保留数据库记录，项目根目录和项目外路径禁止操作。
- 扫描项目持久化显示扫描中、已暂停、取消中、已取消、已完成和失败状态，并显示当前项目、阶段、文件及精确进度；项目行按状态着色。
- 全量项目扫描、普通/项目增量查重和项目追加扫描会根据当前阶段的实际处理速度动态显示预计剩余时间；盘点与特征提取分别估算，暂停时间不计入 ETA。
- 512 MiB 默认按需 LRU 缩略图缓存；重复结果同时显示 A/B 图片或视频缩略图，视频封面由 FFmpeg 在匹配区间按需生成；默认模糊、点击清晰、隐藏和清理；缓存目录自动排除扫描。
- 深色 Tk/ttk UI：仪表盘、扫描项目、增量查重、重复组、隔离区、错误和设置七个页面；安装 `tkinterdnd2` 后支持拖放。
- 增量输入列表支持多选移除和一键清空；扫描错误支持清除单条和一键清空。
- 扫描错误可通过按钮或双击在资源管理器中定位对应文件；文件已移动或删除时会打开最近仍存在的父目录，离线磁盘会给出明确提示。
- 重复结果按最近扫描时间倒序展示；全局相似度阈值同时控制新结果保存和历史结果显示，exact 不受阈值过滤。
- 设置可控制是否检测同一直接父目录内的文件；默认关闭，同一文件夹候选会在图片局部验证和视频序列对齐前跳过，不同目录之间仍正常查重。
- 图片查重默认采用平衡档：分桶半径 1、最多 60 个轻量候选、按分桶命中和全局分数排序后最多验证 20 个 ORB 候选；当前图片的解码和 ORB 描述子在本次候选批次内只计算一次，不持久化局部特征。
- ORB+RANSAC 结果还会验证内点凸包覆盖、横纵跨度、`4×4` 网格分布以及低分辨率灰度/边缘主体结构；集中在角落水印或单一局部区域的匹配不会仅凭高内点率判为重复。
- 设置页提供双重确认的“清除所有应用数据”：清除数据库/WAL、项目、特征、结果、缩略图、日志和配置后关闭程序，绝不删除扫描目录中的原始媒体；隔离区仍有文件时会阻止操作。
- 图片支持并排和重叠透明度滑块；视频支持 A/B 分别播放、同步播放匹配区间、区间跳转和匹配时间轴。
- 重复列表支持水平/垂直滚动、清理单条判定记录和一键清空全部判定记录；清理记录不会删除媒体文件。
- 重复组支持在“原始展示”和“按文件 A/B 所在文件夹聚合”之间切换；父目录组合不区分 A/B 方向但严格区分路径字母大小写，展开聚合组后才能对具体条目执行文件操作。
- 安全隔离区移动前确认，保存原路径/隔离路径/时间并支持冲突安全恢复；所有移动和恢复写入审计日志，不提供永久删除。
- 重复结果可分别定位文件 A/B，也可在二次确认后将任一文件移入 Windows 回收站；不提供永久删除回退，成功和失败均写入审计日志。

## 环境要求

- Windows 10/11
- Python 3.11 x64（也兼容更新版本）
- FFmpeg 6 或更新版本，`ffmpeg.exe` 与 `ffprobe.exe` 均在 `PATH`

程序运行本身不访问网络。首次安装 Python 包当然需要从包源下载依赖；也可使用组织内部镜像或离线 wheel 目录安装。

## 开发运行

PowerShell：

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
python -m mediadedup
```

也可双击 `run_windows.bat`。该脚本启用便携模式，数据库、项目定义、配置、日志和缩略图位于程序目录的 `data` 子目录；复制整个 MediaDedup 目录到另一台电脑即可带走项目数据库，首次启动会要求修复不存在的项目路径。直接通过已安装的命令启动时，默认数据位于 `%LOCALAPPDATA%\MediaDedup`。环境变量 `MEDIADEDUP_DATA_DIR` 可显式指定数据目录。

FFmpeg 检查：

```powershell
ffmpeg -version
ffprobe -version
```

### Linux、群晖 SSH 与 macOS 直接运行

项目提供 POSIX shell 安装和启动脚本：

```bash
chmod +x setup.sh run_server.sh
./setup.sh
./run_server.sh
```

`setup.sh` 会选择 Python 3.11+、创建 `.venv`、安装项目并检查 FFmpeg。`run_server.sh` 第一次交互启动会依次询问：

1. 应用数据目录；
2. 后端可见的媒体根目录。

首次配置会分别写入独立的服务端 bootstrap 文件和数据目录中的 `config.toml`，后续启动不会重复询问。数据目录不可用时不会改用其他位置创建空数据库；已保存的 NAS 媒体根目录暂时离线时，服务仍可启动并按存储等待策略处理。

无交互的 SSH、systemd 或自动部署必须显式提供环境变量：

```bash
MEDIADEDUP_DATA_DIR=/srv/mediadedup/data \
MEDIADEDUP_MEDIA_ROOTS=/mnt/nas/media \
MEDIADEDUP_INCREMENTAL_ROOTS=/mnt/nas/incoming \
MEDIADEDUP_HOST=0.0.0.0 \
MEDIADEDUP_PORT=8765 \
./run_server.sh
```

多个媒体根目录使用 `|` 分隔：

```bash
MEDIADEDUP_MEDIA_ROOTS='/mnt/nas/photos|/mnt/nas/videos' ./run_server.sh
```

也可以不使用脚本，直接执行等价命令：

```bash
python3 -m mediadedup.api.server \
  --data-root /srv/mediadedup/data \
  --media-root /mnt/nas/media \
  --incremental-root /mnt/nas/incoming \
  --host 0.0.0.0 \
  --port 8765
```

服务端同时提供 Web 页面，启动后直接访问 `http://服务器IP:8765`，不需要再运行单独的 Linux GUI 进程。

## 测试

```powershell
python -m pytest
python scripts\generate_test_media.py test-media
```

测试覆盖精确副本、重压缩、缩放、格式转换、裁剪、水印、黑边、旋转、同主体不同画面反例、中文/空格路径、损坏媒体、扫描时文件消失、离线根目录、任务恢复、未变化跳过、视频重编码/缩放/首尾增删/片段/轻微变速/竖屏裁剪，以及十万条索引记录的有界候选查询和旧库无损迁移。

## 第二阶段算法与复杂度

- 图片候选召回：每个 16 位哈希段查询汉明半径 2 的邻桶，查询数和每段返回数均有硬上限；约为 `O(S × B × log N)`，默认 `S=8`（pHash+dHash）、`B=137`，不随媒体对数平方增长。
- ORB 局部验证：只处理已召回候选；特征提取近似 `O(P)`，暴力 KNN 约 `O(K1×K2)`，`K` 默认最多 1600；RANSAC 最多 2000 次迭代。描述子比较后释放。
- 视频采样：默认只在最多 24 个均匀时间点执行按需定位抽帧，不再顺序解码整段视频寻找场景变化。
- 视频对齐：最多 `min(n×m, 20000)` 个动态规划单元，空间和时间均为 `O(n×m)`；新特征正常 `n,m≤24`，并兼容历史高帧数特征。
- 隔离和恢复：同盘移动通常 `O(1)` 元数据操作，跨盘移动为 `O(file_size)`；路径碰撞按顺序寻找安全名称。

默认阈值位于 `config.example.toml`：结果显示/保存阈值 0.80、默认不检测同一直接父目录内文件、图片平衡档候选 60/局部验证 20/分桶半径 1、图片全局同源分数 0.86、局部比率测试 0.75、最少匹配 12、最少 RANSAC 内点 8、内点率 0.35、重叠率 0.22、内点凸包 0.025、横纵跨度 0.20、最少网格 3、主体结构相似度 0.50；视频帧哈希距离 12、序列覆盖判定分数 0.55、速度范围 0.88–1.12、最多 24 帧和 20000 个对齐单元。场景检测代码保留，但默认关闭。

第二阶段不保存 ORB/AKAZE 描述子，因此图片特征库只增加每媒体一行质量指标，通常约 64–100 字节。新视频最多 24 个采样帧，每帧的时间、哈希、裁剪哈希和颜色均为紧凑 BLOB；历史 128 帧特征不强制重建，仍可兼容查询。

## 打包

先安装开发依赖，再在 Windows x64 环境执行：

```powershell
python -m PyInstaller --noconfirm --clean --windowed --name MediaDedup --paths src --collect-all tkinterdnd2 --add-data "src\mediadedup\db\migrations;mediadedup\db\migrations" src\mediadedup\app.py
```

产物位于 `dist\MediaDedup`。FFmpeg 有两种部署方式：

1. 推荐让用户安装 FFmpeg 并加入 `PATH`，便于独立更新。
2. 随安装包分发获得许可的 `ffmpeg.exe`/`ffprobe.exe`，并在启动脚本中把其目录加入 `PATH`。

发布前应在 Windows 10 与 11 的普通用户账户中测试中文长路径、只读移动硬盘、休眠唤醒和磁盘中途移除。若要突破传统 `MAX_PATH`，还应在安装器 manifest 中启用 `longPathAware`，并确认系统组策略允许 Win32 长路径。

## 项目结构

```text
MediaDedup/
├─ pyproject.toml
├─ config.example.toml
├─ run_windows.bat
├─ setup.sh
├─ run_server.sh
├─ scripts/
│  └─ generate_test_media.py
├─ src/mediadedup/
│  ├─ app.py, config.py, models.py, logging_setup.py
│  ├─ db/                 # SQLite 数据层、扫描项目和前向迁移
│  ├─ features/           # 签名、图片和视频特征
│  ├─ matching/           # 分桶候选与精排
│  ├─ platform/           # Windows 文件身份和路径规范化
│  ├─ services/           # 盘点、任务编排和缩略图缓存
│  └─ ui/                 # Tk/ttk 桌面界面
└─ tests/
```

## 当前边界

- 极短、镜像、强特效、非线性变速或大面积遮挡视频仍可能漏检；重复纹理和拼接画面可能干扰序列对齐。
- ORB 对纯色、低纹理、严重模糊图片缺少关键点，此时会回退到全局感知特征，水印与局部修改分类仍是启发式提示。
- 双视频播放由本机 `ffplay` 的两个播放器窗口承担，同步启动存在操作系统调度造成的少量毫秒级偏差。
- 推荐保留是可解释的启发式评分，不等同于主观审美，也不会触发自动隔离或删除。
- 阈值是保守初始值，实际大库上线前应使用用户自己的脱敏样本做校准。

## 安全说明

扫描仅以读取方式打开媒体。软件不会自动删除、覆盖或移动收藏文件；只有用户明确确认时才移入隔离区或系统回收站。回收站操作不含永久删除回退，并写入本地审计日志。路径可出现在本地日志中；开启“日志隐藏路径”后，新日志记录可使用不可逆短摘要代替路径。缩略图缓存可随时清理，隐私模式可配置退出自动清理。

## Docker 与跨平台服务端部署

群晖使用的系统叫 **DiskStation Manager（DSM）**，它是基于 Linux 的 NAS 操作系统。DSM 7 中的 **Container Manager** 可以直接创建和管理 Compose 项目。MediaDedup 的容器是普通 Linux 容器，同一份 `Dockerfile`/`compose.yaml` 可用于：

- 群晖 DSM 7 + Container Manager；
- 普通 Linux + Docker Engine；
- Windows 10/11 + Docker Desktop（Linux containers）；
- macOS + Docker Desktop。

镜像使用 Python 3.11 slim，并内置 FFmpeg/ffprobe。当前没有发布预构建镜像，因此默认在部署机器上构建；这也能让 x86-64 和 ARM64 主机各自获得正确架构的 Python/OpenCV 依赖。构建需要联网下载系统包和 Python 包，构建完成后的正常扫描不连接云端。

### 容器目录

容器内固定使用两个彼此分离的挂载点：

| 容器路径 | 内容 | 要求 |
|---|---|---|
| `/var/lib/mediadedup` | SQLite、WAL、配置、缩略图、日志、备份、隔离区 | 必须可写，推荐 NAS 本机可靠磁盘，不要放普通 SMB/NFS 挂载 |
| `/media` | 图片和视频收藏库 | 扫描时可只读；若要使用回收站、隔离和恢复功能则必须可写 |
| `/tmp` | FFmpeg 和运行时临时数据 | Compose 使用 512 MiB tmpfs，不持久化 |

特别注意：项目路径填写的是**后端看到的绝对路径**。宿主机 `/volume1/photos/family`、`D:\Media\family` 或 `/Users/me/Media/family` 映射到 `/media` 后，在 MediaDedup 新建项目时统一填写 `/media/family`。浏览器所在电脑的路径对服务端没有意义。

### Docker Compose 快速启动

在项目根目录执行：

```bash
cp .env.example .env
```

编辑 `.env`，必须显式设置媒体目录和应用数据目录；二者都是 Docker 宿主机上的绝对路径。常见示例：

```dotenv
# 群晖/Linux
MEDIADEDUP_MEDIA_PATH=/volume1/media
MEDIADEDUP_DATA_PATH=/volume1/docker/mediadedup/data
MEDIADEDUP_INCREMENTAL_PATH=/volume1/incoming

# Windows Docker Desktop（另一个示例，不要与上面同时保留）
# MEDIADEDUP_MEDIA_PATH=D:/Media
# MEDIADEDUP_DATA_PATH=D:/MediaDedupData
# MEDIADEDUP_INCREMENTAL_PATH=D:/Incoming

# macOS Docker Desktop
# MEDIADEDUP_MEDIA_PATH=/Users/your-name/Media
# MEDIADEDUP_DATA_PATH=/Users/your-name/MediaDedupData
# MEDIADEDUP_INCREMENTAL_PATH=/Users/your-name/Incoming
```

`MEDIADEDUP_MEDIA_PATH` 是正式媒体库，`MEDIADEDUP_INCREMENTAL_PATH` 是等待增量查重的外部文件目录，二者分别映射为容器中的 `/media` 和 `/incoming`。它们都可以是后端宿主机已经挂载好的 NAS 共享。`MEDIADEDUP_DATA_PATH` 必须是可靠的宿主机本地文件系统；不要把 SQLite 数据目录设置成普通 `\\nas\share\MediaDedupData`、SMB 或 NFS 路径。群晖的 `/volume1/docker/mediadedup/data` 属于 DSM 本机文件系统，可以使用。

首次构建并后台启动：

```bash
docker compose build
docker compose up -d
docker compose ps
```

Compose 会把两个外部路径映射为固定容器路径：

```text
宿主机 MEDIADEDUP_MEDIA_PATH  → /media
宿主机 MEDIADEDUP_DATA_PATH   → /var/lib/mediadedup
```

程序初次启动会自动把 `/media` 写入媒体目录浏览配置，把 `/var/lib/mediadedup` 用作数据库、WAL、缩略图、日志、配置、备份和隔离区。因此项目数据库保存的是 `/media/...`，更换宿主机后只需保持容器内映射点不变。

不使用 Compose 时，Linux/群晖可以直接执行：

```bash
docker build -t mediadedup:local .
docker run -d \
  --name mediadedup-server \
  --restart unless-stopped \
  --init \
  -p 8765:8765 \
  -e MEDIADEDUP_DATA_DIR=/var/lib/mediadedup \
  -e MEDIADEDUP_BOOTSTRAP_FILE=/var/lib/mediadedup/bootstrap.toml \
  -e MEDIADEDUP_MEDIA_ROOTS=/media \
  -e MEDIADEDUP_INCREMENTAL_ROOTS=/incoming \
  --mount type=bind,source=/volume1/docker/mediadedup/data,target=/var/lib/mediadedup \
  --mount type=bind,source=/volume1/media,target=/media \
  --mount type=bind,source=/volume1/incoming,target=/incoming \
  mediadedup:local
```

Windows PowerShell + Docker Desktop 示例：

```powershell
docker build -t mediadedup:local .
docker run -d `
  --name mediadedup-server `
  --restart unless-stopped `
  --init `
  -p 8765:8765 `
  -e MEDIADEDUP_DATA_DIR=/var/lib/mediadedup `
  -e MEDIADEDUP_BOOTSTRAP_FILE=/var/lib/mediadedup/bootstrap.toml `
  -e MEDIADEDUP_MEDIA_ROOTS=/media `
  -e MEDIADEDUP_INCREMENTAL_ROOTS=/incoming `
  --mount "type=bind,source=D:/MediaDedupData,target=/var/lib/mediadedup" `
  --mount "type=bind,source=D:/Media,target=/media" `
  --mount "type=bind,source=D:/Incoming,target=/incoming" `
  mediadedup:local
```

本机访问：`http://127.0.0.1:8765`。查看日志、健康状态和停止服务：

```bash
docker compose logs -f --tail=200 server
docker compose exec server python -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8765/api/v1/health')))"
docker compose stop
```

更新代码后重新构建：

```bash
docker compose build --pull
docker compose up -d
```

删除容器但保留数据：

```bash
docker compose down
```

`docker compose down` 不会删除这里使用的宿主机绑定目录。不要手动删除 `MEDIADEDUP_DATA_PATH`，除非确认要清空数据库、特征、缩略图和配置。

可以用下面的流程验证持久化：先创建一个项目，然后记录健康接口中的数据目录，删除并重建容器，再确认项目仍存在。

```bash
docker compose exec server python -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8765/api/v1/settings'))['data_root'])"
docker compose down
docker compose up -d
```

只要没有删除宿主机的 `MEDIADEDUP_DATA_PATH`，项目、媒体索引、特征、重复结果和缩略图都会恢复。删除容器、删除镜像、重新构建镜像均不会删除这两个 bind mount 的源目录。

### 局域网和远程访问

默认 `.env.example` 只监听 `127.0.0.1`，避免服务意外暴露。需要让其他电脑访问时，可改为 NAS/主机的某个局域网地址，或在可信局域网/VPN 中使用：

```dotenv
MEDIADEDUP_LISTEN_ADDRESS=0.0.0.0
MEDIADEDUP_PORT=8765
```

然后访问 `http://NAS或服务器IP:8765`；Windows 客户端首次填写同一地址即可。当前阶段服务端没有用户登录、TLS 和互联网级访问控制，**不要把 8765 端口直接映射到公网**。跨互联网使用时，应先接入 WireGuard/Tailscale 等 VPN，或在反向代理前增加 HTTPS 与身份认证。

服务端必须保持单实例、单 Uvicorn worker：扫描控制器和 SQLite 单写线程不能由多个进程或多个容器同时操作同一个数据目录。不要添加 `--workers 2`，也不要把 Compose 服务扩容为多个副本。

### 群晖 DSM 7 部署

1. 在套件中心安装 **Container Manager**（是否可用取决于 NAS 型号/CPU）。
2. 将项目源码放到例如 `/volume1/docker/mediadedup/app`。
3. 创建 `/volume1/docker/mediadedup/data`，并确保 Container Manager 对数据目录和媒体共享文件夹有权限。
4. 在源码目录复制 `.env.example` 为 `.env`，设置 `MEDIADEDUP_DATA_PATH`、`MEDIADEDUP_MEDIA_PATH` 和监听地址。
5. Container Manager → 项目 → 新增，项目路径选择源码目录，来源选择现有 `compose.yaml`，然后构建并启动。
6. 打开 `http://群晖IP:8765`，新建项目时使用 `/media` 或 `/media/子目录`。

加密共享文件夹未解锁/未挂载时，`/media` 可能仍表现为空目录或不可读。MediaDedup 会把任务置为 `WAITING_FOR_STORAGE`/`RETRYING`，不会因此批量删除历史文件记录；但 Compose 自身的 bind mount 必须在容器创建时有效。如果群晖重启后挂载关系异常，先解锁共享文件夹，再在 Container Manager 中重启 MediaDedup 项目。

在 Linux 容器中，“系统回收站”遵循 FreeDesktop/挂载卷能力，与 DSM File Station 回收站不是同一个保证机制。正式 NAS 使用建议优先选择 MediaDedup 的隔离区；如果只需扫描，把 `compose.yaml` 中 `/media` 挂载改为 `read_only: true`，即可从容器层禁止移动或删除媒体。

### Windows 与 macOS 注意事项

- Docker Desktop 必须运行 **Linux container**；Windows 路径在 `.env` 中建议写成 `D:/Media`。
- Docker Desktop 设置中需要允许对应磁盘/目录的文件共享，否则容器会看到空目录或权限错误。
- macOS 同样需要在 Docker Desktop 中授权媒体目录；外置磁盘重新挂载后应重新检查 `/api/v1/health`。
- 浏览器和 Windows 客户端只负责界面；OpenCV、Pillow、FFmpeg、SQLite 和所有特征分析都在容器中运行。
- “打开文件/所在文件夹”操作发生在服务端。群晖或无桌面的 Linux 容器无法替客户端打开资源管理器，但预览、查重、隔离和数据操作仍可使用。

### 请求流程和架构

```mermaid
flowchart LR
    W["Web 浏览器"] -->|"GET / 与 /assets"| A["FastAPI + Web UI"]
    C["Windows WebView 客户端"] -->|"HTTP REST"| A
    A --> S["应用服务 / 扫描任务控制器"]
    S --> D["SQLite WAL\n/var/lib/mediadedup"]
    S --> T["缩略图与隔离区\n/var/lib/mediadedup"]
    S --> M["Pillow / OpenCV / FFmpeg\n/media"]
    S --> H["存储健康检查与退避恢复"]
```

典型请求顺序：

1. 浏览器请求 `/` 和 `/assets/*`，服务端返回静态 Web 界面。
2. 页面请求 `GET /api/v1/health`、`GET /api/v1/dashboard` 和 `GET /api/v1/projects` 获得状态。
3. 用户启动扫描后，页面向项目/任务 REST 接口提交请求；耗时工作进入服务端后台线程，HTTP 请求不会一直占用到扫描结束。
4. 页面通过 `GET /api/v1/events` 的 SSE 长连接接收任务进度，并只更新发生变化的 DOM 节点；15 秒低频轮询仅作为服务重启和其他客户端修改数据时的兜底。
5. 扫描器直接读取 `/media`，在本机数据卷提交小批量 SQLite 事务，并调用 FFmpeg/ffprobe；原始媒体不会上传到云端。
6. 只有用户打开预览或播放时，浏览器才按需请求缩略图或媒体内容。远程浏览器因此会在局域网内接收预览数据，但媒体不会发送给第三方服务。

可用于运维检查的主要地址：

```text
GET  /api/v1/health/live        容器存活检查（不探测 NAS）
GET  /api/v1/health             综合健康检查
GET  /api/v1/dashboard          仪表盘统计
GET  /api/v1/projects           项目和存储状态
GET  /api/v1/tasks              扫描任务列表
GET  /api/v1/events             SSE 任务事件
GET  /docs                      FastAPI 交互式接口文档
GET  /openapi.json              OpenAPI 定义
```
