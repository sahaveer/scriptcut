# ScriptCut

Turn a talking-head recording into a clean first cut by editing its transcript.
Free and open source (Apache-2.0). Everything runs on your own PC.

Windows 10/11 (64-bit) only for now.

## Install

1. Download this repository as a ZIP (Code > Download ZIP) and extract it anywhere, for example to your Desktop.
2. Double-click `ScriptCut.bat`.

The first start downloads a private copy of Python 3.12 and the app's packages into
`%LOCALAPPDATA%\ScriptCut\runtime` (a few hundred MB, a few minutes). Every download is checked
against a pinned SHA-256. If Windows asks to install the Microsoft Visual C++ runtime, allow it;
the speech engine needs it. Later starts take a few seconds and download nothing.

Apart from that Microsoft runtime, nothing is installed system-wide and nothing is added to PATH.
To remove ScriptCut, delete the extracted folder and `%LOCALAPPDATA%\ScriptCut`. Your projects
and exports stay in `Documents\ScriptCut` until you delete them. The Visual C++ runtime is shared
with other apps; remove it from Windows Settings > Apps only if nothing else needs it.

## First run

Your browser opens on the setup screen. To get started, install FFmpeg and one speech model of your choice.

| Tool | Size | Why |
| --- | --- | --- |
| FFmpeg (LGPL build) | about 82 MB | reads and exports video |
| One speech model of your choice | about 0.49 to 3.1 GB | turns speech into a transcript |

| Speech model | Download size | Approx. GPU memory | Note |
| --- | --- | --- | --- |
| Small | 0.49 GB | 1 GB | Fastest, least accurate. For slow PCs. |
| Medium | 1.53 GB | 2.5 GB | Balanced. |
| Large v3 Turbo (recommended) | 1.62 GB | 2.5 GB | Best balance of speed and accuracy. |
| Large v3 | 3.09 GB | 4.5 GB | Most accurate, about twice as slow as Turbo. |

All four models cover 99 languages and run on CPU. ScriptCut can also use a supported NVIDIA
GPU. You can install several models and choose which one ScriptCut uses. Downloads are checked
against pinned hashes and resume if the connection drops. Allow the model's download size plus
about 1 GB of free space. If FFmpeg is already installed on your PC, ScriptCut uses it.

Then the four steps: **Add** a recording, wait for the **AI first cut**, **Review** the transcript
(click words to cut them), and **Export** an MP4 and an SRT caption file.

Keep the black ScriptCut window open while you work. Closing it stops the app.

## Privacy

Everything runs on your PC. Your recordings, transcripts and exports never leave it. ScriptCut
listens only on `127.0.0.1`, so other devices on your network cannot reach it, and each start
uses a new access token. The only network traffic is the one-time downloads above, from
python.org, the Python Package Index, GitHub (FFmpeg), Hugging Face (the model) and, only if
it is missing, Microsoft (the Visual C++ runtime).

## For developers

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m scriptcut
.venv\Scripts\python -m pytest -q
```

Tests that render video need FFmpeg on PATH.

## Extensions

ScriptCut loads compatible API v1 extensions from `%LOCALAPPDATA%\ScriptCut\extensions`
when it starts. Only install extensions you trust. They run locally and may add editing
steps, a caption preview, or extra files to Export. Projects use the `.scriptcut`
format and retain extension data when you open them without the extension.
