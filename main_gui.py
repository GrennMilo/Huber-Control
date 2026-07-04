import sys
import os
import csv
import time
import threading
from datetime import datetime

# PyQt5 imports
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QLabel, QLineEdit, QCheckBox, QPushButton, QComboBox,
    QTableWidget, QTableWidgetItem, QDoubleSpinBox, QSpinBox, QFrame,
    QSplitter, QHeaderView
)
from PyQt5.QtCore import QThread, pyqtSignal, Qt, QTimer
from PyQt5.QtGui import QFont

# Matplotlib imports for embedded plotting
import matplotlib
matplotlib.use('Qt5Agg')
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas

# Local Huber controller imports
from huber_interface import HuberThermostat
from safety_manager import SafetyManager
from ramp_manager import RampManager

# Thread safety lock for serial port access
thermostat_lock = threading.Lock()

class ThermostatWorker(QThread):
    """
    Background worker thread handling real-time serial updates, physical simulation,
    watchdog keep-alive pings, safety guard checks, ramp profile updates, and CSV logging.
    """
    # Signal emitted every 1s containing full device telemetry
    data_updated = pyqtSignal(dict)

    def __init__(self, thermostat, safety_manager, ramp_manager):
        super().__init__()
        self.thermostat = thermostat
        self.safety_manager = safety_manager
        self.ramp_manager = ramp_manager
        self.running = True
        
        # Watchdog settings (controlled from GUI)
        self.watchdog_enabled = False
        self.watchdog_timeout = 10
        
        # Logging configurations
        self.log_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_log.csv")
        self._ensure_log_file()
        
    def _ensure_log_file(self):
        """Creates the data log CSV file with headers if it does not exist."""
        if not os.path.exists(self.log_file):
            try:
                with open(self.log_file, "w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow([
                        "Timestamp", "Setpoint", "JacketTemp", "ProcessTemp", 
                        "Mode", "Active", "ProgramStatus", "AlarmActive", "AlarmReason"
                    ])
            except Exception as e:
                print(f"Error creating log file: {e}")

    def run(self):
        logging_interval = 1.0  # seconds
        last_program_status = "inactive"
        backup_tmax = self.safety_manager.tmax
        backup_delta_t = self.safety_manager.delta_t_max
        
        last_watchdog_state = False
        last_watchdog_feed_time = 0
        
        while self.running:
            try:
                start_time = time.time()
                now = start_time
                
                with thermostat_lock:
                    # Update simulated physics
                    if self.thermostat.sim_active:
                        self.thermostat.update_sim_physics()
                    
                    # Read telemetry
                    sp, ti, te = self.thermostat.read_temperatures()
                    status = self.thermostat.read_status()
                
                # Check safety
                is_safe, safety_msg = self.safety_manager.check(ti, te, self.thermostat)
                
                # Feed or disable hardware watchdog timer (vWD1, Address 40)
                if self.watchdog_enabled:
                    if not last_watchdog_state or (now - last_watchdog_feed_time >= (self.watchdog_timeout / 2.0)):
                        with thermostat_lock:
                            self.thermostat.feed_hardware_watchdog(self.watchdog_timeout)
                        last_watchdog_feed_time = now
                else:
                    if last_watchdog_state:
                        with thermostat_lock:
                            self.thermostat.feed_hardware_watchdog(0)
                last_watchdog_state = self.watchdog_enabled
                
                # Update program scheduler
                feedback_temp = te if (status["mode"] == "process") else ti
                if feedback_temp is None:
                    feedback_temp = 20.0
                    
                ramp_status = self.ramp_manager.update(self.thermostat, feedback_temp)
                
                # Manage phase transitions for safety and modes
                curr_program_status = ramp_status["status"]
                if curr_program_status == "running":
                    if last_program_status != "running":
                        backup_tmax = self.safety_manager.tmax
                        backup_delta_t = self.safety_manager.delta_t_max
                    
                    idx = ramp_status["current_phase_idx"]
                    if 0 <= idx < len(self.ramp_manager.phases):
                        phase = self.ramp_manager.phases[idx]
                        self.safety_manager.tmax = phase["tmax"]
                        self.safety_manager.delta_t_max = phase["delta_t_max"]
                        
                        phase_mode = phase["control_mode"]
                        if status["mode"] != phase_mode:
                            with thermostat_lock:
                                self.thermostat.set_control_mode(phase_mode)
                else:
                    if last_program_status == "running":
                        self.safety_manager.tmax = backup_tmax
                        self.safety_manager.delta_t_max = backup_delta_t
                
                last_program_status = curr_program_status
                
                # Prepare package payload
                timestamp_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                payload = {
                    "timestamp": timestamp_str,
                    "setpoint": sp,
                    "jacket": ti,
                    "process": te,
                    "active": status["active"],
                    "mode": status["mode"],
                    "error_code": status["error_code"],
                    "warning_code": status["warning_code"],
                    "reliability": status.get("reliability", 100.0),
                    "simulate": self.thermostat.sim_active,
                    "port": self.thermostat.port or "Simulation Mode",
                    "safety_alarm_active": self.safety_manager.alarm_active,
                    "safety_alarm_reason": self.safety_manager.alarm_reason,
                    "safety_tmax": self.safety_manager.tmax,
                    "safety_deltat": self.safety_manager.delta_t_max,
                    "program": ramp_status
                }
                
                # Log to CSV
                try:
                    with open(self.log_file, "a", newline="", encoding="utf-8") as f:
                        writer = csv.writer(f)
                        writer.writerow([
                            timestamp_str,
                            sp if sp is not None else 0.0,
                            ti if ti is not None else 0.0,
                            te if te is not None else 0.0,
                            status["mode"],
                            1 if status["active"] else 0,
                            ramp_status["status"],
                            1 if self.safety_manager.alarm_active else 0,
                            self.safety_manager.alarm_reason
                        ])
                except Exception as e:
                    print(f"Logging error: {e}")
                
                # Emit signal to GUI
                self.data_updated.emit(payload)
                
                # Maintain exactly 1.0s interval
                elapsed = time.time() - start_time
                sleep_time = max(0.1, logging_interval - elapsed)
                time.sleep(sleep_time)
                
            except Exception as e:
                print(f"Worker thread execution error: {e}")
                time.sleep(1.0)


class HuberControllerGUI(QMainWindow):
    """
    Main PyQt5 application window implementing the Huber Thermostat Control UI.
    Follows a strictly minimalist, monochrome dark/light layout.
    """
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Huber Thermostat Controller")
        self.resize(1000, 750)
        
        # Initialize Core components
        self.thermostat = HuberThermostat(port=None, simulate=True)
        self.thermostat.connect()
        self.safety_manager = SafetyManager(tmax=80.0, delta_t_max=20.0, enabled=True)
        self.ramp_manager = RampManager()
        
        # Internal states
        self.current_theme = "dark"
        self.history_timestamps = []
        self.history_setpoints = []
        self.history_jackets = []
        self.history_processes = []
        self.max_history_points = 600 # ~10 mins history in GUI
        
        # Build UI layout
        self.init_ui()
        
        # Initialize background worker
        self.worker = ThermostatWorker(self.thermostat, self.safety_manager, self.ramp_manager)
        self.worker.data_updated.connect(self.handle_data_update)
        self.worker.start()
        
        # Set default styling
        self.apply_theme()

    def init_ui(self):
        """Construct the widget hierarchy according to the minimalist mockup layout."""
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(12)
        
        # --- 1. HEADER ROW (Configuration & Inline Port selection) ---
        header_frame = QFrame()
        header_frame.setObjectName("HeaderFrame")
        header_frame.setFixedHeight(50)
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(10, 5, 10, 5)
        
        title_label = QLabel("Huber Thermostat Controller")
        title_label.setFont(QFont("Consolas", 14, QFont.Bold))
        header_layout.addWidget(title_label)
        header_layout.addStretch()
        
        # Inline configuration
        config_layout = QHBoxLayout()
        config_layout.setSpacing(10)
        
        config_layout.addWidget(QLabel("COM Port:"))
        self.port_input = QLineEdit("COM3")
        self.port_input.setFixedWidth(80)
        config_layout.addWidget(self.port_input)
        
        self.sim_checkbox = QCheckBox("Simulate")
        self.sim_checkbox.setChecked(True)
        config_layout.addWidget(self.sim_checkbox)
        
        self.apply_config_btn = QPushButton("Apply Port")
        self.apply_config_btn.clicked.connect(self.apply_config)
        config_layout.addWidget(self.apply_config_btn)
        
        self.status_pipe1 = QLabel("|")
        config_layout.addWidget(self.status_pipe1)
        
        self.status_label = QLabel("SIMULATING")
        self.status_label.setFont(QFont("Consolas", 10, QFont.Bold))
        self.status_label.setStyleSheet("color: #ff9900;")
        config_layout.addWidget(self.status_label)
        
        self.status_pipe2 = QLabel("|")
        config_layout.addWidget(self.status_pipe2)
        
        self.reliability_label = QLabel("Reliability: 100%")
        config_layout.addWidget(self.reliability_label)
        
        header_layout.addLayout(config_layout)
        header_layout.addStretch()
        
        # Theme toggle
        self.theme_btn = QPushButton("Toggle Theme")
        self.theme_btn.clicked.connect(self.toggle_theme)
        header_layout.addWidget(self.theme_btn)
        
        main_layout.addWidget(header_frame)
        
        # --- 2. TOP ROW (Live Readings - 4 flat cards) ---
        readings_layout = QHBoxLayout()
        readings_layout.setSpacing(10)
        
        self.sp_card = self.create_reading_box("Setpoint")
        self.jacket_card = self.create_reading_box("Jacket (TI)")
        self.process_card = self.create_reading_box("Process (TE)")
        self.delta_card = self.create_reading_box("Delta-T")
        
        readings_layout.addWidget(self.sp_card)
        readings_layout.addWidget(self.jacket_card)
        readings_layout.addWidget(self.process_card)
        readings_layout.addWidget(self.delta_card)
        
        main_layout.addLayout(readings_layout)
        
        # --- 3. MIDDLE ROW (Manual controls left, global safety right) ---
        mid_layout = QHBoxLayout()
        mid_layout.setSpacing(15)
        
        # Left Panel: Thermoregulation Control
        ctrl_frame = QFrame()
        ctrl_layout = QVBoxLayout(ctrl_frame)
        ctrl_layout.addWidget(QLabel("Thermoregulation Control"))
        
        btn_control_layout = QHBoxLayout()
        self.start_btn = QPushButton("START Control")
        self.start_btn.clicked.connect(lambda: self.set_active_state(True))
        self.stop_btn = QPushButton("STOP Control")
        self.stop_btn.clicked.connect(lambda: self.set_active_state(False))
        btn_control_layout.addWidget(self.start_btn)
        btn_control_layout.addWidget(self.stop_btn)
        ctrl_layout.addLayout(btn_control_layout)
        
        mode_select_layout = QHBoxLayout()
        mode_select_layout.addWidget(QLabel("Manual Mode:"))
        self.mode_jacket_btn = QPushButton("Jacket Target")
        self.mode_jacket_btn.clicked.connect(lambda: self.set_control_mode("jacket"))
        self.mode_process_btn = QPushButton("Process Target")
        self.mode_process_btn.clicked.connect(lambda: self.set_control_mode("process"))
        mode_select_layout.addWidget(self.mode_jacket_btn)
        mode_select_layout.addWidget(self.mode_process_btn)
        ctrl_layout.addLayout(mode_select_layout)
        
        setpoint_input_layout = QHBoxLayout()
        setpoint_input_layout.addWidget(QLabel("Setpoint (°C):"))
        self.setpoint_val_input = QDoubleSpinBox()
        self.setpoint_val_input.setRange(-50.0, 200.0)
        self.setpoint_val_input.setSingleStep(0.5)
        self.setpoint_val_input.setValue(20.0)
        self.setpoint_val_input.setFixedWidth(85)
        self.set_setpoint_btn = QPushButton("Set")
        self.set_setpoint_btn.clicked.connect(self.set_setpoint)
        setpoint_input_layout.addWidget(self.setpoint_val_input)
        setpoint_input_layout.addWidget(self.set_setpoint_btn)
        setpoint_input_layout.addStretch()
        ctrl_layout.addLayout(setpoint_input_layout)
        
        mid_layout.addWidget(ctrl_frame)
        
        # Right Panel: Global Safety & Watchdog
        safety_frame = QFrame()
        safety_layout = QVBoxLayout(safety_frame)
        safety_layout.addWidget(QLabel("Global Safety Parameters"))
        
        limits_layout = QHBoxLayout()
        limits_layout.addWidget(QLabel("Global Tmax:"))
        self.tmax_input = QDoubleSpinBox()
        self.tmax_input.setRange(0, 250)
        self.tmax_input.setValue(80.0)
        self.tmax_input.setFixedWidth(80)
        
        limits_layout.addWidget(self.tmax_input)
        limits_layout.addWidget(QLabel("Global Delta-T:"))
        self.deltat_input = QDoubleSpinBox()
        self.deltat_input.setRange(1, 100)
        self.deltat_input.setValue(20.0)
        self.deltat_input.setFixedWidth(80)
        limits_layout.addWidget(self.deltat_input)
        safety_layout.addLayout(limits_layout)
        
        self.safety_enable_cb = QCheckBox("Enable Safety Monitor")
        self.safety_enable_cb.setChecked(True)
        safety_layout.addWidget(self.safety_enable_cb)
        
        watchdog_layout = QHBoxLayout()
        self.watchdog_enable_cb = QCheckBox("Hardware Watchdog")
        watchdog_layout.addWidget(self.watchdog_enable_cb)
        watchdog_layout.addWidget(QLabel("Timeout (s):"))
        self.watchdog_timeout_val = QSpinBox()
        self.watchdog_timeout_val.setRange(3, 150)
        self.watchdog_timeout_val.setValue(10)
        self.watchdog_timeout_val.setFixedWidth(60)
        watchdog_layout.addWidget(self.watchdog_timeout_val)
        safety_layout.addLayout(watchdog_layout)
        
        self.apply_safety_btn = QPushButton("Apply Safety & Watchdog")
        self.apply_safety_btn.clicked.connect(self.apply_safety_config)
        safety_layout.addWidget(self.apply_safety_btn)
        
        # Alarm Banner
        self.alarm_banner = QLabel("SYSTEM SAFE")
        self.alarm_banner.setAlignment(Qt.AlignCenter)
        self.alarm_banner.setFont(QFont("Consolas", 10, QFont.Bold))
        self.alarm_banner.setFixedHeight(30)
        self.alarm_banner.setStyleSheet("border: 1px solid #1a5c1a; color: #44cc44;")
        safety_layout.addWidget(self.alarm_banner)
        
        self.clear_alarm_btn = QPushButton("Clear Alarm & Errors")
        self.clear_alarm_btn.clicked.connect(self.clear_alarm)
        self.clear_alarm_btn.setVisible(False)
        safety_layout.addWidget(self.clear_alarm_btn)
        
        mid_layout.addWidget(safety_frame)
        
        main_layout.addLayout(mid_layout)
        
        # --- 4. RAMP PROGRAM SCHEDULER (Full Width) ---
        prog_frame = QFrame()
        prog_layout = QVBoxLayout(prog_frame)
        prog_layout.addWidget(QLabel("Ramp Program Scheduler (Software Profile)"))
        
        # Scheduler Table
        self.phases_table = QTableWidget(0, 8)
        self.phases_table.setHorizontalHeaderLabels([
            "Phase", "Type", "Target (°C)", "Duration (m)", "Target Mode", "Tmax (°C)", "Delta-T (°C)", "Action"
        ])
        self.phases_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.phases_table.setFixedHeight(120)
        prog_layout.addWidget(self.phases_table)
        
        # Scheduler Inputs
        inputs_layout = QHBoxLayout()
        inputs_layout.addWidget(QLabel("Type:"))
        self.phase_type_select = QComboBox()
        self.phase_type_select.addItems(["Ramp (Linear)", "Soak (Hold)", "Step (Immediate)"])
        inputs_layout.addWidget(self.phase_type_select)
        
        inputs_layout.addWidget(QLabel("Target (°C):"))
        self.phase_target_input = QDoubleSpinBox()
        self.phase_target_input.setRange(-50.0, 200.0)
        self.phase_target_input.setValue(30.0)
        self.phase_target_input.setFixedWidth(70)
        inputs_layout.addWidget(self.phase_target_input)
        
        inputs_layout.addWidget(QLabel("Duration (min):"))
        self.phase_dur_input = QSpinBox()
        self.phase_dur_input.setRange(1, 1440)
        self.phase_dur_input.setValue(10)
        self.phase_dur_input.setFixedWidth(60)
        inputs_layout.addWidget(self.phase_dur_input)
        
        inputs_layout.addWidget(QLabel("Target Mode:"))
        self.phase_mode_select = QComboBox()
        self.phase_mode_select.addItems(["Process", "Jacket"])
        inputs_layout.addWidget(self.phase_mode_select)
        
        inputs_layout.addWidget(QLabel("Tmax (°C):"))
        self.phase_tmax_input = QSpinBox()
        self.phase_tmax_input.setRange(0, 250)
        self.phase_tmax_input.setValue(80)
        self.phase_tmax_input.setFixedWidth(55)
        inputs_layout.addWidget(self.phase_tmax_input)
        
        inputs_layout.addWidget(QLabel("Delta-T (°C):"))
        self.phase_deltat_input = QSpinBox()
        self.phase_deltat_input.setRange(1, 100)
        self.phase_deltat_input.setValue(20)
        self.phase_deltat_input.setFixedWidth(55)
        inputs_layout.addWidget(self.phase_deltat_input)
        
        self.add_phase_btn = QPushButton("Add Phase")
        self.add_phase_btn.clicked.connect(self.add_phase)
        inputs_layout.addWidget(self.add_phase_btn)
        
        prog_layout.addLayout(inputs_layout)
        
        # Loader & Program Controls
        prog_ctrls_layout = QHBoxLayout()
        self.upload_program_btn = QPushButton("Upload Program")
        self.upload_program_btn.clicked.connect(self.upload_program)
        self.upload_program_btn.setEnabled(False)
        self.clear_program_btn = QPushButton("Clear List")
        self.clear_program_btn.clicked.connect(self.clear_program)
        
        prog_ctrls_layout.addWidget(self.upload_program_btn)
        prog_ctrls_layout.addWidget(self.clear_program_btn)
        prog_ctrls_layout.addStretch()
        
        self.prog_start_btn = QPushButton("Start")
        self.prog_start_btn.clicked.connect(lambda: self.send_program_action("start"))
        self.prog_start_btn.setEnabled(False)
        self.prog_pause_btn = QPushButton("Pause")
        self.prog_pause_btn.clicked.connect(lambda: self.send_program_action("pause"))
        self.prog_pause_btn.setEnabled(False)
        self.prog_resume_btn = QPushButton("Resume")
        self.prog_resume_btn.clicked.connect(lambda: self.send_program_action("resume"))
        self.prog_resume_btn.setEnabled(False)
        self.prog_stop_btn = QPushButton("Stop")
        self.prog_stop_btn.clicked.connect(lambda: self.send_program_action("stop"))
        self.prog_stop_btn.setEnabled(False)
        
        prog_ctrls_layout.addWidget(self.prog_start_btn)
        prog_ctrls_layout.addWidget(self.prog_pause_btn)
        prog_ctrls_layout.addWidget(self.prog_resume_btn)
        prog_ctrls_layout.addWidget(self.prog_stop_btn)
        prog_layout.addLayout(prog_ctrls_layout)
        
        # Execution Telemetry
        exec_telemetry_layout = QHBoxLayout()
        self.prog_state_lbl = QLabel("State: INACTIVE")
        self.prog_phase_lbl = QLabel("Phase: --")
        self.prog_time_lbl = QLabel("Time Remaining: --:--")
        
        exec_telemetry_layout.addWidget(self.prog_state_lbl)
        exec_telemetry_layout.addStretch()
        exec_telemetry_layout.addWidget(self.prog_phase_lbl)
        exec_telemetry_layout.addStretch()
        exec_telemetry_layout.addWidget(self.prog_time_lbl)
        prog_layout.addLayout(exec_telemetry_layout)
        
        main_layout.addWidget(prog_frame)
        
        # --- 5. REAL-TIME GRAPH (Matplotlib Canvas) ---
        self.plot_frame = QFrame()
        plot_box = QVBoxLayout(self.plot_frame)
        plot_box.setContentsMargins(5, 5, 5, 5)
        
        # Embedded Matplotlib Chart Canvas
        self.fig = Figure(facecolor='#000000')
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        self.ax.set_facecolor('#000000')
        self.ax.tick_params(colors='#ffffff', labelsize=8)
        self.ax.grid(True, color='#222222', linestyle='-', linewidth=0.5)
        
        plot_box.addWidget(self.canvas)
        main_layout.addWidget(self.plot_frame)
        
        # Footer
        footer_label = QLabel("Huber Thermostat Controller App © 2026. Minimalist Version.")
        footer_label.setAlignment(Qt.AlignCenter)
        footer_label.setStyleSheet("color: #666666; font-size: 10px;")
        main_layout.addWidget(footer_label)

    def create_reading_box(self, label_text):
        """Helper to create a unified minimalist reading display card."""
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        
        lbl = QLabel(label_text.upper())
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet("color: #666666; font-size: 10px; font-weight: bold;")
        
        val = QLabel("--.- °C")
        val.setAlignment(Qt.AlignCenter)
        val.setFont(QFont("Consolas", 18, QFont.Bold))
        
        layout.addWidget(lbl)
        layout.addWidget(val)
        
        # Store label object reference for easy value updates
        frame.val_lbl = val
        return frame

    # --- UI EVENT HANDLERS ---

    def toggle_theme(self):
        """Swaps stylesheets and chart layouts between Dark and Light mode."""
        if self.current_theme == "dark":
            self.current_theme = "light"
        else:
            self.current_theme = "dark"
        self.apply_theme()
        self.replot_chart()

    def apply_theme(self):
        """Applies strict monochrome minimalist styling to QWidgets."""
        if self.current_theme == "dark":
            qss = """
                QWidget {
                    background-color: #000000;
                    color: #e0e0e0;
                    font-family: 'Consolas', 'Courier New', monospace;
                    font-size: 12px;
                }
                QFrame {
                    border: 1px solid #333333;
                }
                QLabel {
                    border: none;
                }
                QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox {
                    background-color: #000000;
                    border: 1px solid #333333;
                    color: #ffffff;
                    padding: 4px;
                }
                QPushButton {
                    background-color: #000000;
                    border: 1px solid #444444;
                    color: #ffffff;
                    padding: 5px 10px;
                    font-weight: normal;
                }
                QPushButton:hover {
                    background-color: #ffffff;
                    color: #000000;
                    border-color: #ffffff;
                }
                QPushButton:disabled {
                    color: #2b2b2b;
                    border-color: #222222;
                }
                QTableWidget {
                    border: 1px solid #333333;
                    gridline-color: #222222;
                    background-color: #000000;
                }
                QHeaderView::section {
                    background-color: #111111;
                    color: #ffffff;
                    border: 1px solid #222222;
                    padding: 3px;
                }
                QTableCornerButton::section {
                    background-color: #111111;
                    border: 1px solid #222222;
                }
            """
            self.setStyleSheet(qss)
            self.fig.set_facecolor('#000000')
            self.ax.set_facecolor('#000000')
            self.ax.tick_params(colors='#ffffff')
            self.ax.grid(True, color='#151515')
            
        else:
            qss = """
                QWidget {
                    background-color: #ffffff;
                    color: #000000;
                    font-family: 'Consolas', 'Courier New', monospace;
                    font-size: 12px;
                }
                QFrame {
                    border: 1px solid #000000;
                }
                QLabel {
                    border: none;
                }
                QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox {
                    background-color: #ffffff;
                    border: 1px solid #000000;
                    color: #000000;
                    padding: 4px;
                }
                QPushButton {
                    background-color: #ffffff;
                    border: 1px solid #000000;
                    color: #000000;
                    padding: 5px 10px;
                    font-weight: normal;
                }
                QPushButton:hover {
                    background-color: #000000;
                    color: #ffffff;
                    border-color: #000000;
                }
                QPushButton:disabled {
                    color: #cccccc;
                    border-color: #eeeeee;
                }
                QTableWidget {
                    border: 1px solid #000000;
                    gridline-color: #cccccc;
                    background-color: #ffffff;
                }
                QHeaderView::section {
                    background-color: #eeeeee;
                    color: #000000;
                    border: 1px solid #cccccc;
                    padding: 3px;
                }
                QTableCornerButton::section {
                    background-color: #eeeeee;
                    border: 1px solid #cccccc;
                }
            """
            self.setStyleSheet(qss)
            self.fig.set_facecolor('#ffffff')
            self.ax.set_facecolor('#ffffff')
            self.ax.tick_params(colors='#000000')
            self.ax.grid(True, color='#e5e5e5')

    def apply_config(self):
        """Configures COM port connection parameters."""
        port = self.port_input.text().strip()
        simulate = self.sim_checkbox.isChecked()
        
        with thermostat_lock:
            self.thermostat.disconnect()
            self.thermostat = HuberThermostat(port=port if port else None, simulate=simulate)
            success = self.thermostat.connect()
            
            # Pass connection directly to worker thread reference
            self.worker.thermostat = self.thermostat
            
        # Re-fetch chart history on COM port changes
        self.history_timestamps.clear()
        self.history_setpoints.clear()
        self.history_jackets.clear()
        self.history_processes.clear()
        
        state_str = "Simulating" if simulate else f"Online ({port})"
        print(f"Applied Port Config. Mode: {state_str}. Connection status: {success}")

    def set_active_state(self, active):
        """Enable or disable temperature control."""
        if active and self.safety_manager.alarm_active:
            print("Cannot start: safety alarm active!")
            return
        with thermostat_lock:
            self.thermostat.set_temp_active(active)

    def set_control_mode(self, mode):
        """Switch controller manual mode (jacket vs process)."""
        with thermostat_lock:
            self.thermostat.set_control_mode(mode)

    def set_setpoint(self):
        """Update setpoint manually from QDoubleSpinBox."""
        if self.ramp_manager.status == "running":
            print("Cannot change setpoint: ramp program running.")
            return
        target = self.setpoint_val_input.value()
        with thermostat_lock:
            self.thermostat.set_setpoint(target)

    def apply_safety_config(self):
        """Submit safety thresholds and enable/disable hardware watchdog thread ping."""
        tmax = self.tmax_input.value()
        deltat = self.deltat_input.value()
        enabled = self.safety_enable_cb.isChecked()
        
        # Apply safety settings
        self.safety_manager.update_limits(tmax, deltat, enabled)
        
        # Pass watchdog feeds directly to worker parameters
        self.worker.watchdog_enabled = self.watchdog_enable_cb.isChecked()
        self.worker.watchdog_timeout = self.watchdog_timeout_val.value()
        print("Safety & Watchdog settings applied.")

    def clear_alarm(self):
        """Send resets to clear errors and active safety bans."""
        with thermostat_lock:
            self.thermostat.clear_errors()
        self.safety_manager.alarm_active = False
        self.safety_manager.alarm_reason = ""
        self.alarm_banner.setText("SYSTEM SAFE")
        self.alarm_banner.setStyleSheet("border: 1px solid #1a5c1a; color: #44cc44;")
        self.clear_alarm_btn.setVisible(False)

    # --- SCHEDULER PROGRAM BUILDING ---

    def add_phase(self):
        """Append a program phase parameters row into the table widget."""
        row_idx = self.phases_table.rowCount()
        self.phases_table.insertRow(row_idx)
        
        # Get values
        phase_type_raw = self.phase_type_select.currentText()
        phase_type = "ramp" if "Ramp" in phase_type_raw else "soak" if "Soak" in phase_type_raw else "step"
        target = self.phase_target_input.value()
        duration = self.phase_dur_input.value()
        mode = self.phase_mode_select.currentText().lower()
        tmax = self.phase_tmax_input.value()
        deltat = self.phase_deltat_input.value()
        
        self.phases_table.setItem(row_idx, 0, QTableWidgetItem(f"Phase {row_idx + 1}"))
        self.phases_table.setItem(row_idx, 1, QTableWidgetItem(phase_type))
        self.phases_table.setItem(row_idx, 2, QTableWidgetItem(f"{target:.1f}"))
        self.phases_table.setItem(row_idx, 3, QTableWidgetItem(str(duration)))
        self.phases_table.setItem(row_idx, 4, QTableWidgetItem(mode))
        self.phases_table.setItem(row_idx, 5, QTableWidgetItem(str(tmax)))
        self.phases_table.setItem(row_idx, 6, QTableWidgetItem(str(deltat)))
        
        # Delete row button
        del_btn = QPushButton("Delete")
        del_btn.setStyleSheet("font-size: 10px; padding: 2px;")
        del_btn.clicked.connect(lambda _, r=row_idx: self.remove_phase(r))
        self.phases_table.setCellWidget(row_idx, 7, del_btn)
        
        self.upload_program_btn.setEnabled(True)

    def remove_phase(self, row):
        """Remove a phase row and re-render remaining indices."""
        self.phases_table.removeRow(row)
        # Update labels of phase counts
        for r in range(self.phases_table.rowCount()):
            self.phases_table.setItem(r, 0, QTableWidgetItem(f"Phase {r + 1}"))
            # Rebind delete action callback index
            del_btn = QPushButton("Delete")
            del_btn.setStyleSheet("font-size: 10px; padding: 2px;")
            del_btn.clicked.connect(lambda _, row_idx=r: self.remove_phase(row_idx))
            self.phases_table.setCellWidget(r, 7, del_btn)
            
        if self.phases_table.rowCount() == 0:
            self.upload_program_btn.setEnabled(False)

    def clear_program(self):
        """Reset table entries."""
        self.phases_table.setRowCount(0)
        self.upload_program_btn.setEnabled(False)
        self.ramp_manager.stop()

    def upload_program(self):
        """Serialize QTableWidget items into ramp manager configuration structures."""
        phases_list = []
        for r in range(self.phases_table.rowCount()):
            phase = {
                "type": self.phases_table.item(r, 1).text(),
                "target_temp": float(self.phases_table.item(r, 2).text()),
                "duration": int(self.phases_table.item(r, 3).text()),
                "control_mode": self.phases_table.item(r, 4).text(),
                "tmax": float(self.phases_table.item(r, 5).text()),
                "delta_t_max": float(self.phases_table.item(r, 6).text())
            }
            phases_list.append(phase)
            
        self.ramp_manager.load_program(phases_list)
        self.prog_start_btn.setEnabled(True)
        print("Ramp program uploaded successfully.")

    def send_program_action(self, action):
        """Submit command execution states (start/stop/pause) to the profile manager."""
        if self.safety_manager.alarm_active and action in ["start", "resume"]:
            print("Cannot run program: safety alarm active!")
            return
            
        with thermostat_lock:
            sp, ti, te = self.thermostat.read_temperatures()
            status = self.thermostat.read_status()
            
        current_temp = te if (status["mode"] == "process") else ti
        if current_temp is None:
            current_temp = 20.0
            
        if action == "start":
            if not status["active"]:
                with thermostat_lock:
                    self.thermostat.set_temp_active(True)
            self.ramp_manager.start(current_temp)
        elif action == "pause":
            self.ramp_manager.pause()
        elif action == "resume":
            if not status["active"]:
                with thermostat_lock:
                    self.thermostat.set_temp_active(True)
            self.ramp_manager.resume()
        elif action == "stop":
            self.ramp_manager.stop()

    # --- REAL-TIME GRAPH & DATA FEED ---

    def handle_data_update(self, payload):
        """
        PyQt slot connected to background worker thread signal.
        Updates GUI element labels and pushes telemetry data into Matplotlib array coordinate buffers.
        """
        # 1. Update Connection status text in header
        if payload["simulate"]:
            self.status_label.setText("SIMULATING (USB Offline)")
            self.status_label.setStyleSheet("color: #888888;")
        else:
            self.status_label.setText(f"ONLINE: {payload['port']}")
            self.status_label.setStyleSheet("color: #44cc44;" if self.current_theme == "dark" else "color: #008800;")
            
        self.reliability_label.setText(f"Reliability: {int(payload['reliability'])}%")
        
        # 2. Update Live Readings displays
        self.sp_card.val_lbl.setText(f"{payload['setpoint']:.2f} °C" if payload["setpoint"] is not None else "--.- °C")
        self.jacket_card.val_lbl.setText(f"{payload['jacket']:.2f} °C" if payload["jacket"] is not None else "--.- °C")
        self.process_card.val_lbl.setText(f"{payload['process']:.2f} °C" if payload["process"] is not None else "--.- °C")
        
        if payload["jacket"] is not None and payload["process"] is not None:
            delta = abs(payload["jacket"] - payload["process"])
            self.delta_card.val_lbl.setText(f"{delta:.2f} °C")
        else:
            self.delta_card.val_lbl.setText("--.- °C")
            
        # 3. Update active control status toggles
        if payload["active"]:
            self.start_btn.setStyleSheet("background-color: #ffffff; color: #000000;" if self.current_theme == "dark" else "background-color: #000000; color: #ffffff;")
            self.stop_btn.setStyleSheet("")
        else:
            self.start_btn.setStyleSheet("")
            self.stop_btn.setStyleSheet("background-color: #ffffff; color: #000000;" if self.current_theme == "dark" else "background-color: #000000; color: #ffffff;")
            
        if payload["mode"] == "process":
            self.mode_process_btn.setStyleSheet("background-color: #ffffff; color: #000000;" if self.current_theme == "dark" else "background-color: #000000; color: #ffffff;")
            self.mode_jacket_btn.setStyleSheet("")
        else:
            self.mode_process_btn.setStyleSheet("")
            self.mode_jacket_btn.setStyleSheet("background-color: #ffffff; color: #000000;" if self.current_theme == "dark" else "background-color: #000000; color: #ffffff;")
            
        # 4. Safety parameters & alarm banner
        if payload["safety_alarm_active"]:
            self.alarm_banner.setText("ALARM SHUTDOWN TRIGGERED")
            self.alarm_banner.setStyleSheet("border: 1px solid #ff0000; color: #ff3333; background-color: #2b0000;")
            self.clear_alarm_btn.setVisible(True)
        else:
            self.alarm_banner.setText("SYSTEM SAFE")
            self.alarm_banner.setStyleSheet("border: 1px solid #1a5c1a; color: #44cc44;")
            self.clear_alarm_btn.setVisible(False)
            
        # Feed back current active limits
        self.tmax_input.setValue(payload["safety_tmax"])
        self.deltat_input.setValue(payload["safety_deltat"])
        
        # 5. Program controller buttons states
        prog = payload["program"]
        self.prog_state_lbl.setText(f"State: {prog['status'].upper()}")
        
        if prog["status"] == "inactive":
            self.prog_state_lbl.setStyleSheet("")
            self.prog_phase_lbl.setText("Phase: --")
            self.prog_time_lbl.setText("Time Remaining: --:--")
            
            self.prog_start_btn.setEnabled(self.phases_table.rowCount() > 0)
            self.prog_pause_btn.setEnabled(False)
            self.prog_resume_btn.setEnabled(False)
            self.prog_stop_btn.setEnabled(False)
        elif prog["status"] == "running":
            self.prog_state_lbl.setStyleSheet("color: #44cc44;")
            self.prog_phase_lbl.setText(f"Phase: {prog['current_phase_idx'] + 1} / {prog['phases_total']}")
            
            rem_secs = max(0, prog["phase_total_seconds"] - prog["phase_elapsed_seconds"])
            mins = int(rem_secs // 60)
            secs = int(rem_secs % 60)
            self.prog_time_lbl.setText(f"Time Remaining: {mins:02d}:{secs:02d}")
            
            self.prog_start_btn.setEnabled(False)
            self.prog_pause_btn.setEnabled(True)
            self.prog_resume_btn.setEnabled(False)
            self.prog_stop_btn.setEnabled(True)
        elif prog["status"] == "paused":
            self.prog_state_lbl.setStyleSheet("color: #ff9900;")
            self.prog_phase_lbl.setText(f"Phase: {prog['current_phase_idx'] + 1} / {prog['phases_total']} (PAUSED)")
            
            rem_secs = max(0, prog["phase_total_seconds"] - prog["phase_elapsed_seconds"])
            mins = int(rem_secs // 60)
            secs = int(rem_secs % 60)
            self.prog_time_lbl.setText(f"Time Remaining: {mins:02d}:{secs:02d}")
            
            self.prog_start_btn.setEnabled(False)
            self.prog_pause_btn.setEnabled(False)
            self.prog_resume_btn.setEnabled(True)
            self.prog_stop_btn.setEnabled(True)
        elif prog["status"] == "completed":
            self.prog_state_lbl.setStyleSheet("color: #4488ff;")
            self.prog_phase_lbl.setText("Done")
            self.prog_time_lbl.setText("Time Remaining: 00:00")
            
            self.prog_start_btn.setEnabled(True)
            self.prog_pause_btn.setEnabled(False)
            self.prog_resume_btn.setEnabled(False)
            self.prog_stop_btn.setEnabled(False)
            
        # 6. Append points and Replot chart
        self.history_timestamps.append(datetime.now())
        self.history_setpoints.append(payload["setpoint"] if payload["setpoint"] is not None else 0.0)
        self.history_jackets.append(payload["jacket"] if payload["jacket"] is not None else 0.0)
        self.history_processes.append(payload["process"] if payload["process"] is not None else 0.0)
        
        if len(self.history_timestamps) > self.max_history_points:
            self.history_timestamps.pop(0)
            self.history_setpoints.pop(0)
            self.history_jackets.pop(0)
            self.history_processes.pop(0)
            
        self.replot_chart()

    def replot_chart(self):
        """Draws the dynamic temperatures curves into the embedded Matplotlib figure axis."""
        self.ax.clear()
        
        is_dark = (self.current_theme == "dark")
        grid_color = '#151515' if is_dark else '#e5e5e5'
        setpoint_color = '#666666'
        jacket_color = '#888888' if is_dark else '#aaaaaa'
        process_color = '#ffffff' if is_dark else '#000000'
        
        # Configure axis parameters
        self.ax.grid(True, color=grid_color, linestyle='-', linewidth=0.5)
        
        if self.history_timestamps:
            # Generate indexes for X axis
            x = list(range(len(self.history_timestamps)))
            
            self.ax.plot(x, self.history_setpoints, color=setpoint_color, linestyle='--', linewidth=1.2, label='Setpoint')
            self.ax.plot(x, self.history_jackets, color=jacket_color, linestyle='-', linewidth=1.5, label='Jacket (TI)')
            self.ax.plot(x, self.history_processes, color=process_color, linestyle='-', linewidth=2.0, label='Process (TE)')
            
        self.ax.legend(loc='upper right', frameon=False, prop={'size': 7})
        self.ax.set_ylabel("Temperature (°C)", fontsize=8)
        self.canvas.draw()

    def closeEvent(self, event):
        """Ensure background worker threads are shutdown before app exit."""
        self.worker.running = False
        self.worker.wait()
        self.thermostat.disconnect()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = HuberControllerGUI()
    window.show()
    sys.exit(app.exec_())
