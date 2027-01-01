# ScriptCut

Turn a talking-head recording into a clean first cut by editing its transcript.
Free and open source (Apache-2.0). Everything runs on your own PC.

Windows 10/11 (64-bit) only for now.

## Install

1. Download `ScriptCut_Setup.exe` from the newest ScriptCut for Windows entry on the [Releases page](https://github.com/sahaveer/scriptcut/releases) and open it.
2. Open ScriptCut from the Start menu or the Desktop shortcut.

Setup installs ScriptCut with its own private Python for your Windows account and downloads the app's
packages (a few hundred MB, a few minutes). If Windows asks to install the Microsoft Visual C++ runtime, allow it;
the speech engine needs it. Later starts take a few seconds and download nothing.

Apart from that Microsoft runtime, nothing is installed system-wide and nothing is added to PATH.
To remove ScriptCut, uninstall it from Windows Settings > Apps. Speech models and Premium stay in
`%LOCALAPPDATA%\ScriptCut`; delete that folder to free the space. Your projects
and exports stay in `Documents\ScriptCut` until you delete them. If Windows protects Documents from new apps
(Controlled folder access), ScriptCut uses a `ScriptCut` folder in your user folder instead. The Visual C++ runtime is shared
with other apps; remove it from Windows Settings > Apps only if nothing else needs it.

## First run

Your browser opens on the sign-in screen. Enter your email address and the six-digit code it sends you.
You do this once per PC. After that ScriptCut works offline.

Next is the setup screen. To get started, install FFmpeg and one speech model of your choice.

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

Then add a recording in **Projects** and wait for the AI first cut. **Proofread** opens with the transcript:

- Click a word to play from it. A click never cuts.
- Right-click a word or pause to cut it, or to bring it back.
- Double-click a word to correct its text.
- **Trim** moves the start or end of the clicked word by 1 or 5 frames, for example to keep the end of a word that a cut clips.
- Drag to select several words. Backspace cuts them, Enter restores them.
- On a touch screen, tap words to select them, then choose Cut or Restore. Tap one word to trim it.

Under the preview you can also:

- Change the **Frame** to 9:16, 16:9 or 1:1, and move the picture so you stay in it. The preview shows what the export keeps.
- **Add clip** to put another recording at the end of the project. To start with several, choose them together in **Projects**.

**Export** saves an MP4 and an SRT caption file. It checks that your drive has enough space first.

- **Clean voice** removes echo and room noise. It uses DeepFilterNet, a free tool that Export installs when you ask for it (26 MB).
- **Lossless master** saves every kept frame and sound sample as recorded, in a large MKV file for other editors.
- Choose where exports are saved with **Save to** on the Export screen. ScriptCut remembers the folder.
- You can open another project while an export runs. A bar at the bottom shows how far it is.

### Edit on your phone

ScriptCut can open on your phone through your own [Tailscale](https://tailscale.com) account. Tailscale is a separate app
with its own terms; ScriptCut gives no connection of its own.

1. Install Tailscale on your PC and your phone, and sign in to the same account on both.
2. In ScriptCut on the PC, choose **Phone**, then **Turn on**. If Windows asks about the network, choose Allow.
3. Open the address on your phone and type the code.

Phone editing is off each time ScriptCut starts. Keep the PC on while you use it.

Keep the black ScriptCut window open while you work. Closing it stops the app.

## Privacy

Everything runs on your PC. Your recordings, transcripts and exports never leave it. ScriptCut
listens only on `127.0.0.1`, so other devices on your network cannot reach it, and each start
uses a new access token. The one exception is phone editing, which you turn on yourself: ScriptCut then also listens on
your PC's Tailscale address, and a phone must type an 8-digit code first. Ten wrong codes turn it off.

The packaged ScriptCut (installer or ZIP) sends your email address when you sign in. When it starts, it sends your sign-in
token, the app version and a random ID for your PC. This shows the developer who uses the app. Running
ScriptCut from this source code needs no sign-in and sends nothing.

The only other network traffic is the one-time downloads above, from
python.org, the Python Package Index, GitHub (FFmpeg, and Clean voice if you install it), Hugging Face (the model) and, only if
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
steps, a caption preview, a screen before the editor, or extra files to Export. Projects use the `.scriptcut`
format and retain extension data when you open them without the extension.
