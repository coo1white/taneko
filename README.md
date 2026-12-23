# Taneko

[![PyPI](https://img.shields.io/pypi/v/taneko?label=PyPI)](https://pypi.org/project/taneko/)
[![test](https://github.com/coo1white/taneko/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/coo1white/taneko/actions/workflows/test.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Windows | macOS | Linux](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)](https://github.com/coo1white/taneko#快速上手)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/coo1white/taneko/blob/main/LICENSE)

*Stay with me, even when the connection drops.*

> 只下长视频里的一段：和下整条一样快，断了接着下。
> Download just one part of a long video: as fast as the whole file, and it resumes if it stops.

**不再更新：** 0.1.3 是最后一版，不再加功能，也不再回复 issue。现有的功能照常能用。网站改版后下不了时，多半更新 yt-dlp 就好，做法见“怎么更新？”。

**No longer updated:** 0.1.3 is the last version. It keeps working; if a site changes, update yt-dlp.

## 它能做什么

- **只下你要的一段**：写好开始和结束时间，只下这段，速度和下整条一样。
- **断了接着下**：断网、关机、链接过期，再跑一次就行，已下的部分不会丢。
- **旧的半截文件接着用**：以前没下完的文件放进项目文件夹，加 `--sections` 下载，Taneko 找到它对应的时间，只补缺的部分。
- **画质不变**：不重新编码。下完自动检查画面有没有断档、声音有没有空白；源视频自己就有的停顿（例如录屏）会说明，不算出错。

## 为什么不直接用 yt-dlp？

下**整条**视频时，[yt-dlp](https://github.com/yt-dlp/yt-dlp) 自己就能续传，不需要 Taneko。只下**一段**时就不一样了：

| 下 9 小时直播里的 5 分钟 | yt-dlp `--download-sections` | Taneko |
|---|---|---|
| 用时 | 176 秒 | 约 50 秒 |
| 中途关掉终端，再跑一次 | 从零开始 | 接着下 |

2026-11-16 在 Windows 上实测，YouTube 1440p。yt-dlp 下一段时改用 ffmpeg 下载，ffmpeg 不能续传。Taneko 读视频文件自带的索引，只下这一段的字节。

- **适合**：只要长视频里的一段，比如 9 小时直播里的一局。
- **不太需要**：只下整条视频。直接用 yt-dlp 就够了，Taneko 本来也是用它取视频地址。
- **不做**：字幕。下完后可以用 [VideoLingo](https://github.com/Huanshere/VideoLingo) 或 [pyvideotrans](https://github.com/jianchang512/pyvideotrans)。

## 快速上手

下面是最常见的用法，共 3 步。需要 Python 3.11 或更新（Ubuntu 24.04、Debian 12 起自带的就够新）。

### 1. 安装

先装 FFmpeg、deno 和 pipx，再用 pipx 装 Taneko。yt-dlp 会跟着 Taneko 一起装上。

**Windows**（PowerShell 或 cmd）：

```bash
winget install Python.Python.3.12 Gyan.FFmpeg DenoLand.Deno
```

关掉终端，重新打开一个，再运行：

```bash
py -m pip install --user pipx
py -m pipx ensurepath
```

再关掉终端、重新打开，然后：

```bash
pipx install taneko
```

**macOS**：

```bash
brew install ffmpeg deno pipx
pipx ensurepath
pipx install taneko
```

再关掉终端、重新打开。

**Linux**（Ubuntu / Debian）：

```bash
sudo apt install ffmpeg pipx unzip curl
curl -fsSL https://deno.land/install.sh | sh
pipx ensurepath
pipx install taneko
```

再关掉终端、重新打开。

装好后检查一遍：

```bash
taneko doctor
```

缺什么，它会告诉你怎么装。

Taneko 默认读取 Firefox 的登录信息（cookies），能下更多视频，比如会员视频。没装 Firefox 也能下，只是不登录。

### 2. 建一个项目

```bash
taneko init game3 "https://www.youtube.com/watch?v=..." --section 4:13:00-5:08:00
```

- `game3`：项目名，也是下好的文件名（`game3.mkv`），所以不能有 `:`、`?`、`*` 之类的符号，也不能以 `-` 开头；最长约 80 个汉字，下整条时约 55 个。
- 网址：前后加英文引号，免得 `&` 之类的符号被终端误读。要单个视频的网址（带 `&list=` 也行，只下这一个），不能是整个播放列表。
- `--section`：开始-结束时间，可写 `4:13:00`、`13:00` 或 `780`（秒）。中文的冒号和波浪线也认。多短都行，比如 `4:13:00-4:14:00` 只下 1 分钟。不写就下整条视频。超出视频结尾时，下载前就会告诉你视频有多长。

项目建在用户目录下的 `taneko/projects/game3/`（Windows 是 `C:\Users\你的用户名\taneko\projects\game3\`）。屏幕上会显示完整路径。

### 3. 下载

```bash
taneko run game3
```

屏幕最后会显示检查结果和文件位置，例如：

```text
检查结果：视频时长 64.5 秒；音频从 0.0 秒到 64.5 秒
完成：C:\Users\你的用户名\taneko\projects\game3\game3.mkv
```

视频比你要的长几秒，这是正常的：画面要从开始时间之前最近的关键帧开始，才能不重新编码（有的视频关键帧隔得很远，会多出几十秒）。声音也从那里开始，开头不会没声音。检查没通过时，会显示“错误：”和原因，不会覆盖旧文件。

**中途断了？** 再跑一次同样的命令。

**卸载**：`pipx uninstall taneko`。下好的视频在 `taneko/projects/` 里，不会被删。

## 常见问题

**怎么看下到哪了？**
下载时屏幕上有进度条。`taneko status` 列出所有项目，哪些下完了、哪些还没。

**我有一个以前没下完的文件，能用吗？**
能。把它改名成 `name` 写的名字（例如 `game3.mkv`），放进项目文件夹，运行 `taneko fetch game3 --sections`，只补缺的部分。直接 `run` 时，YouTube、B 站这类视频会整段重下（通常更快），旧文件不用，也不删，改名为 `game3.mkv.old` 留着。下整条视频的项目（没写 `--section`）不能这样用：文件夹里有能打开的 `game3.mkv` 就算下完了，会直接跳过。

它要是和这一段的画面对不上，会报错。这时运行 `taneko fetch game3 --sections --no-seed`，就不用它、从头下，旧文件同样改名留着。

**下完后想换一段，或者换个网址？**
改 `meta.json`，再跑 `run`。Taneko 会重新下，以前下好的移到项目文件夹的 `_old1` 里，不要了可以自己删；想换回去，就把 `_old1` 里的文件全部移回来，再把 `meta.json` 改回去。

**下到一半想换画质？**
改 `meta.json` 里 `"fetch"` 的 `"format"`，再跑 `run`：以前下的一半接不上，会移到 `_old1`，从头下新的画质。已经下完的不会自动换，用 `taneko fetch game3 --force` 重新下。

**不用 Firefox？**
建项目时加 `--browser chrome`。写 `--browser none` 表示不读浏览器的登录信息。Windows 上 Chrome 的登录信息常常读不出来（会报 Failed to decrypt with DPAPI，是 yt-dlp 的已知问题），这时改用 Firefox，或用下一条说的 cookies.txt。

**在没有浏览器的服务器上下？**
YouTube 和 B 站常常拦云服务器的地址，要求登录。在自己电脑的浏览器里导出 cookies.txt（Netscape 格式，用浏览器扩展导出），传到服务器上，在 `meta.json` 的 `"fetch"` 里写 `"cookies": "文件路径"`（相对路径从项目文件夹算；Windows 路径里的 `\` 写成 `/`），或者给 `fetch` 加 `--cookies 文件路径`。这个文件等于你的登录状态，别发给别人，也别放进 git。

**要经过代理才能上网？**
先在同一个终端里设好环境变量，再跑 `taneko`（端口换成你的代理软件显示的 HTTP 端口）：Windows PowerShell 写 `$env:HTTPS_PROXY="http://127.0.0.1:7890"`，macOS / Linux 写 `export HTTPS_PROXY=http://127.0.0.1:7890`。`socks5://`、`https://` 开头的，只下一段时用不上：Taneko 会停下并说明，不会绕过代理直接连。下整条视频时可以用。代理只写在 yt-dlp 的设置文件里的，Taneko 看不到，也要设环境变量。

**怎么更新？**
网站一改版，旧的 yt-dlp 就可能下不了，要更新它。两样要分开更新，只更新 Taneko 不会带上 yt-dlp：

```bash
pipx upgrade taneko
pipx runpip taneko install -U "yt-dlp[default]"
```

Taneko 用的是和它装在一起的那份 yt-dlp，更新电脑上另外装的 yt-dlp 没有用。yt-dlp 超过 90 天没更新，`taneko doctor` 会提醒。

**下载失败了？**
看屏幕上“错误：”后面的说明，照着做，再跑一次。说明里有 404 时，是网址写错了，或者视频已经删了，重跑和登录都没有用：先在浏览器里打开网址看看。还不行就[提一个 issue](https://github.com/coo1white/taneko/issues)，附上屏幕上的输出。

## 进阶

<details>
<summary><b>所有命令</b></summary>

```bash
taneko init game3 网址 --section 开始-结束   # 新建项目
taneko run game3            # 跑完所有步骤，已完成的跳过
taneko run .                # 在项目文件夹里运行；也可以给完整路径
taneko status game3         # 一个项目的每一步
taneko status --json        # 进度的 JSON 版，给脚本和 agent 读；出错时是 {"error": "原因"}
taneko fetch game3 --jobs 2 # 只跑下载这一步
taneko doctor               # 检查工具
```

`fetch` 的常用选项：`--force` 重新下载（只下一段时，下好并通过检查后才换掉原来的文件；整条视频时，原来的移到 `_old1` 里留着），`--sections` 改用分段下载，`--keep` 保留中间文件。

`--connections N`（`run` 和 `fetch` 都有）：一个文件同时开 N 条连接（交给 yt-dlp 的 `-N N --http-chunk-size 10M`），默认 1。也可以写在 `meta.json` 的 `"fetch"` 里（`"connections": 4`），命令行优先。只在整条下载和分段下载时有用；按索引、按播放列表下载一段时不受影响。线路比单条连接快时才有帮助；建议 4，开到 16、32 没有更快，反而更容易被限速或 403。

项目可以分组，最多 3 层：`init lol-worlds/game3 网址` 会建在 `projects/lol-worlds/game3/`，之后用 `run game3` 或 `run lol-worlds/game3` 都行。

`init` 写出的 `meta.json` 也可以手动改（`cookies` 可选，有它就不读浏览器；`connections` 可选，默认 1）：

```json
{
  "source_url": "https://www.youtube.com/watch?v=...",
  "section": { "name": "game3", "download": "4:13:00-5:08:00" },
  "fetch": { "browser": "chrome", "cookies": "cookies.txt", "connections": 4 }
}
```

</details>

<details>
<summary><b>从源码运行（不用 pipx）</b></summary>

**Windows**：

```bash
git clone https://github.com/coo1white/taneko.git
python -m pip install "yt-dlp[default]"
python taneko/taneko.py doctor
```

**macOS / Linux**：系统的 Python 常常不让直接用 pip 装东西（报 `externally-managed-environment`），所以先建一个虚拟环境。Ubuntu / Debian 要先 `sudo apt install python3-venv`。

```bash
git clone https://github.com/coo1white/taneko.git
python3 -m venv taneko/.venv
source taneko/.venv/bin/activate
python -m pip install "yt-dlp[default]"
python taneko/taneko.py doctor
```

重新打开终端后，先再运行一次 `source taneko/.venv/bin/activate`。

`[default]` 不能省：少了它，下 YouTube 要用的 yt-dlp-ejs 不会装上，`doctor` 也看不出来。以后更新 yt-dlp，再跑一次 pip 那一行，加上 `-U`。

下面所有 `taneko` 命令都换成 `python taneko/taneko.py`。从源码运行时，项目放在代码文件夹旁边的 `projects/`。

</details>

<details>
<summary><b>下载是怎么做的</b></summary>

- 下整条视频时，交给 yt-dlp，它自己续传。中途网站给的画质变了（例如刚登录），就从头下新的画质。硬盘只剩 100 MiB 时会先停下，腾出地方再重跑，会接着下。
- 只下一段时，先读视频文件自带的索引（MP4 的 `sidx`、WebM 的 Cues），只下这段需要的字节；断了从已下的字节接着下。YouTube、B 站是这种。
- 格式是 HLS（`m3u8` 播放列表，例如 X）时，播放列表记着每一片的时长，只下覆盖这一段的分片；断了跳过已下完的分片。
- 两种都不行的格式（例如正在直播的流、加密的分片）改用分段下载：把时间范围切成小片（默认 600 秒），逐片下载、逐片检查，断了只补缺的片。
- 拼接时，视频在关键帧处接，音频在各自的起点处接，不重新编码。

YouTube 偶尔会对新地址返回 403，Taneko 会等几秒再试，再不行就换新地址，最后改用分段下载。

</details>

<details>
<summary><b>退出码（给脚本和 agent）</b></summary>

| 退出码 | 含义 | 下一步 |
|---|---|---|
| `0` | 成功 | 无 |
| `1` | 出错（输出里有“错误：”） | 看报错，修好再跑 |
| `2` | 命令参数不对 | 看 `--help` |
| `130` | 按了 Ctrl+C | 重跑同一条命令，接着下 |

`status --json` 给出每个项目的 `next`（下一步）和每一步的 `state`（`done` / `next` / `todo`）。某个项目看不了时（例如 `meta.json` 写坏了），它那一行多一个 `error` 说明原因，别的项目照常列出。

</details>

<details>
<summary><b>配置和目录</b></summary>

- 从源码运行时，项目默认在代码文件夹旁边的 `projects/`。用 pip 安装后，默认在用户目录下的 `taneko/projects/`（Windows 是 `C:\Users\你的用户名\taneko\projects`）。`doctor` 会显示实际位置。
- 项目文件夹里，除了 `meta.json` 和视频，还有几个 Taneko 自己记事用的文件，名字以 `_` 开头，不用管：`_fetch.json` 记着下的是哪一段，`_lock` 防止同一个项目同时下两遍，`_parts` 放没下完的部分（下完自动删；下整条视频时是名字里带 `.taneko-` 的文件）。`_old1`、`_old2` 和 `.mkv.old` 是换下来的旧文件，不要了可以自己删。
- 用环境变量改位置：`TANEKO_ROOT`、`TANEKO_PROJECTS`（可以写 `~` 和相对路径）。

</details>

<details>
<summary><b>测过什么（诚实版）</b></summary>

四个环境实测（2026-11-17，同一份代码，全新安装）：

| 功能 | Windows（PowerShell） | Windows（WSL） | Linux（云服务器，GitHub 的 Ubuntu） | macOS（arm64） |
|---|---|---|---|---|
| 安装、`doctor`、`--version` | ✓ | ✓ | ✓ | ✓ |
| YouTube 下一段 | ✓ | ✓ | 网站要求登录（机房地址）→ 用 cookies 文件 | ✓ |
| X 下一段 | ✓ | ✓ | ✓ | ✓ |
| B 站下一段 | ✓ | ✓ | 网站拒绝（412，机房地址）→ 用 cookies 文件 | ✓ |
| 进度行在终端里原地刷新 | ✓ | ✓ | ✓ | ✓ |
| 下到一半按 Ctrl+C，重跑接着下 | ✓ | ✓ | ✓（X） | ✓ |

Windows 用的是 Firefox 登录信息，其他环境都没登录。

WSL 就是 Linux（Ubuntu），走家里的网络，所以家用 Linux 电脑看 WSL 这一列。云服务器那一列的两处失败是网站拦机房地址，不是 Linux 的问题；带上 cookies 文件（见上面的“在没有浏览器的服务器上下？”）通常能过，但我们没有在云服务器上用真账号测过，YouTube 偶尔还会拦。

在真实环境测过：

- 分段下载、半截文件对齐、拼接：一局 55 分钟的 1440p60 视频，复用 41 分钟的旧文件，对齐误差 0.00，视频无断档。
- 按索引下载一段：YouTube 1440p60，中途强行停掉再跑，从已下的 160 MiB 接着下；画面和整条下载逐字节相同，音画差 5～21 毫秒；约 8 MiB/s。Windows 上格式 308+140 跑 3 次，每次约 50 秒（分段下载 176 秒）。
- B 站按索引下载一段（Windows）：1080p，1 分钟和 3 分钟两段都有声音、时长对。从海外下很慢，约 0.1 MiB/s。
- X 按播放列表下载一段（Windows）：1080p 的 2 分钟，下到 11 / 41 片时强行停掉，重跑只下剩下的分片。
- 边收边写和进度行：下到 29.5 MiB 时强行停掉，重跑从 29.5 MiB 接着下。
- 多片同时下载（`--jobs 2`）：同一场比赛的 4 段。

还没测过：B 站下到一半停掉再接着下（机制和 YouTube 相同，有自动测试）；其他用 HLS 的网站（如 Twitch 回放）。

全部问题见 [Issues](https://github.com/coo1white/taneko/issues)，计划见 [ROADMAP.md](https://github.com/coo1white/taneko/blob/main/ROADMAP.md)，架构见 [ARCHITECTURE.md](https://github.com/coo1white/taneko/blob/main/ARCHITECTURE.md)。

</details>

<details>
<summary><b>技术栈</b></summary>

| 层 | 用到的东西 | 做什么 |
|---|---|---|
| 语言 | Python 3.11+，代码只用标准库 | 整个框架。唯一的依赖是 yt-dlp，pip 安装时一起装上，只作为命令调用 |
| 下载 | yt-dlp（Unlicense）+ deno + 浏览器登录信息 | 取视频地址，子进程调用 |
| 按索引下载 | HTTP Range 请求，读 MP4 `sidx` 和 WebM Cues；HLS 读 `m3u8` 播放列表（都是标准库自己写） | 只下需要的字节或分片，断了接着下 |
| 媒体处理 | FFmpeg / ffprobe（LGPL 2.1+，视构建方式可能为 GPL） | 无损截取、拼接、检查，子进程调用 |
| 状态 | 每个项目一个 `meta.json` | 来源、要下的那一段、下载设置 |
| 质量 | `unittest`、Mermaid、Git | 测试、架构图、版本管理 |

Taneko 只调用这些工具，不打包它们的代码。请自行安装，并遵守各自的许可证。

</details>

## 使用提醒

- 只下你有权下载的内容。遵守平台条款和当地法律；转载前确认版权。
- 默认读取本机 Firefox 的登录信息（cookies），只在本地用，不写文件、不上传。
- 用 cookies 文件时，Taneko 只读它，不改它：yt-dlp 用的是一份临时副本，只有你能打开，用完就删（按 Ctrl+C、关掉终端窗口时也删；突然断电，或在 Windows 上直接关窗口时可能会留下，在系统的临时文件夹里，名字以 `taneko-` 开头）。文件只在本地用，不上传。
- 服务器和别人共用时，别在上面用你的登录信息：改用分段下载时，yt-dlp 会把 cookies 写在 ffmpeg 的命令行上，同一台机器上的别人看得到。

## 致敬 BitTorrent

灵感来自 BitTorrent：把大事切成小片，每片单独检查，断了只补缺的。
献给陪我们长大的 BT 下载，感谢 Bram Cohen 和 BitTorrent 社区。

本项目没有 P2P，不会更快（价值在于不丢进度），不是 BitTorrent 的实现或客户端，与 BitTorrent, Inc. 无关。

> Inspired by BitTorrent: split a big job into small pieces, check each piece, and fetch only what is missing. Dedicated to the BT downloads we grew up with. Thanks to Bram Cohen and the BitTorrent community.
>
> Taneko has no P2P and is not faster; its value is that you never lose progress. It is not a BitTorrent implementation or client, and it is not affiliated with BitTorrent, Inc.

## 许可证

[MIT 许可证](https://github.com/coo1white/taneko/blob/main/LICENSE)：可以自由使用、修改、分发，保留版权声明即可。

如果它帮你省了时间，欢迎点右上角的 ⭐ **Star**。这是请求，不是使用条件。

> If taneko saved you time, a ⭐ is the best thanks. It's a request, not a license condition.
