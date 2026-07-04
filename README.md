# Huber Thermostat Controller (PyQt5)

A native, local Python desktop application to control a Huber thermostat (equipped with a Pilot ONE® graphical controller) via a USB virtual COM port.

This application features a strictly **minimalist monochrome design** (Dark/Light themes, flat widgets, system monospace fonts, no animations) and is built using **PyQt5** for the GUI and **Matplotlib** for real-time charting. It operates completely locally, eliminating all web server or browser dependencies.

---

## Features
* **Real-Time Data Charting**: Embedded Matplotlib plot displaying Setpoint (dashed grey), Jacket Temp (solid grey), and Process Temp (solid white/black) in real-time.
* **Safety Monitors**: Real-time Tmax check (for both process and jacket) and Delta-T check (preventing thermal stress on glass reactors) with automatic safety shutdown.
* **Hardware Watchdog (vWD1)**: Integrates with the thermostat's internal watchdog (Address `0x40`). Periodically sends keep-alive pings to automatically shut down the thermostat if the PC or software crashes.
* **Ramp Program Scheduler**: Create, upload, and run multi-phase temperature profiles (Ramp, Soak, Step) with phase-specific control targets (Process or Jacket) and customized safety limits.
* **Simulation Mode**: Built-in physical simulation model of a jacketed reactor, allowing full testing of ramps, safety shutdowns, and GUI components without connected hardware.
* **Automatic CSV Logging**: Records all telemetry to `data_log.csv` at 1-second intervals.
* **Monochrome Styling**: Fully togglable dark theme (black background) and light theme (white background) with sharp lines and high contrast.

---

## 1. Hardware Connection Guide

To connect the Huber thermostat to your Windows 11 PC:
1. **Required Cable**: Use a standard USB-A (or USB-C) to **Mini-USB** cable.
2. **Controller Port**: Connect the Mini-USB end to the **first Mini-USB port from the left** on the bottom of the Pilot ONE® control unit. This port is the slave interface used for remote data communication.
3. **Power On**: Turn on the Huber thermostat.
4. **Drivers (Windows 11)**: 
   * **No external drivers are needed** under Windows 10 or Windows 11.
   * Windows will automatically recognize the device as a standard USB CDC (Communications Device Class) virtual serial port.
5. **Determine the COM Port**:
   * Right-click the Windows Start button and select **Device Manager**.
   * Expand the **Ports (COM & LPT)** section.
   * Locate the port named `Pilot ONE USB CDC` or `USB Serial Device` (e.g. `COM3`). Note this port number.
   * *Note*: If you are using old legacy software like Huber Spy, the COM port number must be changed in the advanced port properties to be between `COM1` and `COM20`.

---

## 2. Software Installation & Setup

### Step 1: Install Python
1. Download the latest Python installer (Python 3.10 or newer recommended) from the official website: [python.org/downloads](https://www.python.org/downloads/).
2. Run the installer.
3. **CRITICAL**: Make sure to check the box that says **"Add Python to PATH"** at the bottom of the installer window before clicking "Install Now".
4. To verify the installation, open Command Prompt (`cmd`) or PowerShell and run:
   ```bash
   python --version
   pip --version
   ```

### Step 2: Install Git
1. Download Git for Windows from: [git-scm.com/download/win](https://git-scm.com/download/win).
2. Run the installer and proceed with the default options.
3. To verify git, open PowerShell and run:
   ```bash
   git --version
   ```

### Step 3: Clone the Repository
Open PowerShell, navigate to the folder where you want to download the application, and run:
```bash
git clone https://github.com/GrennMilo/Huber-Control.git
cd Huber-Control
```

### Step 4: Install Requirements
Install the required packages using pip:
```bash
pip install -r requirements.txt
```
This will automatically download and install `pyserial` (for USB serial communication), `PyQt5` (for the GUI framework), and `matplotlib` (for charting).

---

## 3. Running the Application

To launch the desktop interface, execute:
```bash
python main_gui.py
```

### Initial Configuration:
* By default, the application launches in **Simulation Mode** (the *Simulate* checkbox is ticked).
* To connect to the physical chiller:
  1. Untick the **Simulate** checkbox in the top header.
  2. Type the port name (e.g., `COM3`) into the **COM Port** field.
  3. Click **Apply Port**. The status indicator will change from `SIMULATING` to `ONLINE: COM3`.

---

## 4. How the Safety Watchdog Works
* If **Hardware Watchdog** is checked, the application sends a keep-alive write command to Address `0x40` (vWD1) every 5 seconds with a timeout value of 10s.
* If the PC crashes, power fails, or the program is killed, the thermostat will stop receiving these writes. After 10 seconds of silence, the Pilot ONE will trigger a hardware watchdog fault, shut down the compressors/heaters, and safely enter standby mode.

---

## 5. Technical Details (Hex Temperature Encoding)
The Pilot ONE protocol uses standard 10-character command frames: `{Mttvvvv\r\n`.
* `M`/`S`: Master (PC) / Slave (Thermostat).
* `tt`: Hexadecimal address (e.g., `00` for setpoint, `01` for jacket temp, `3A` for process temp).
* `vvvv`: 16-bit signed integer in hexadecimal representing the temperature in **hundredths of a degree Celsius** ($0.01\text{ °C}$ resolution).

### Formula:
* **Temperature to Hex**:
  $$\text{Hex} = \text{format}(\text{int}(\text{round}(\text{Temp} \times 100)) \ \&\ 0xFFFF, \text{'04X'})$$
  *Example*: $20.00\text{ °C} \rightarrow 2000 \rightarrow \text{0x07D0} \rightarrow$ Command: `{M0007D0\r\n`
  *Example*: $-23.15\text{ °C} \rightarrow -2315 \rightarrow \text{0xF6F5} \rightarrow$ Command: `{M00F6F5\r\n`
* **Hex to Temperature**:
  Convert the 4-char hex string to an integer. If the value $\ge 0x8000$ ($32768$), subtract $0x10000$ ($65536$) to handle the negative two's complement. Divide by $100.0$.
  *Note*: The value $-151.00\text{ °C}$ (Hex `C504`) indicates a disconnected or faulty sensor.
