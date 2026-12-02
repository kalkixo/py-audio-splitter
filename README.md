# EchoSync (py-audio-splitter)

A lightweight Python utility for Windows that captures system audio and broadcasts it simultaneously to multiple connected Bluetooth speakers or headphones.

## Features

- **Multi-Device Output:** Stream system audio to two or more Bluetooth or wired output devices at the same time.
- **No Heavy Virtual Drivers Required:** Uses native Windows audio loopback/capture APIs to duplicate audio streams directly.
- **Independent Volume & Sync Control:** Adjust output levels or delay offsets per speaker to prevent echo caused by Bluetooth latency differences *(remove if not yet implemented)*.
- **Lightweight & Fast:** Runs quietly in the background with minimal CPU overhead.

## Prerequisites

- **OS:** Windows 10 or Windows 11
- **Python:** Python 3.8 or higher
- **Hardware:** Two or more Bluetooth audio devices paired and connected to your PC

## Installation

1. **Clone the repository:**
   ```bash
   git clone https://github.com/kalkixo/py-audio-splitter.git

   cd py-audio-splitter
   ```

2. **Create a virtual environment (optional but recommended):**
   ```bash
   python -m venv venv
   venv\Scripts\activate
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
   *(If you don't have a `requirements.txt` yet, install your core packages directly, e.g. `pip install sounddevice numpy` or `pip install pyaudiowpatch`)*

## Usage

1. Pair and connect all target Bluetooth speakers in **Windows Settings > Bluetooth & devices**.
2. Run the script:
   ```bash
   python audioSplitter.py
   ```
3. Select your primary audio input/loopback source and choose the output speakers you want to stream to.

## How It Works

Windows normally routes desktop audio to a single default playback device. This tool captures the active audio stream via Windows audio loopback and duplicates the PCM audio buffer across multiple selected output streams in real time.

## Troubleshooting

- **Audio crackling or dropouts:** Most built-in laptop Bluetooth adapters have limited bandwidth when driving multiple stereo streams simultaneously. Moving closer to the laptop or using a secondary USB Bluetooth dongle usually resolves interference.
- **Slight echo between speakers:** Different Bluetooth speakers have slightly different internal decoding delays. If one speaker lags behind the other, adjust the delay offset for the faster speaker.

## Roadmap

- [ ] System tray icon for quick device toggling
- [ ] Per-device millisecond delay slider for lip-syncing
- [ ] Save and auto-load favorite speaker presets
- [ ] Standalone `.exe` release via PyInstaller

## Contributing

Contributions, issues, and feature requests are welcome! Feel free to open an issue or submit a pull request.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
