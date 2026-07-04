import time
import serial
import threading
import logging

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
log = logging.getLogger(__name__)

class HuberThermostat:
    """
    Interface for Huber Thermostat using Pilot ONE communication protocol.
    Supports serial communication with robust retries, buffer clearing, and automatic
    reconnection, plus a physical-model simulation engine.
    """
    def __init__(self, port=None, baudrate=9600, timeout=0.8, simulate=True):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.simulate = simulate
        self.ser = None
        self.lock = threading.Lock()
        
        # Connection stability stats
        self.total_transmissions = 0
        self.failed_transmissions = 0
        self.reconnect_attempts = 0
        
        # Simulation States
        self.sim_active = simulate
        self.sim_temp_active = 0      # vTmpActive (0 = off, 1 = on)
        self.sim_temp_mode = 0        # vTmpMode (0 = jacket/internal, 1 = process)
        self.sim_setpoint = 20.0      # vSP
        self.sim_jacket_temp = 20.0    # vTI
        self.sim_process_temp = 20.0   # vTProc (vTE)
        self.sim_error = 0            # vError
        self.sim_warn = 0             # vWarn
        self.sim_watchdog = 0         # vWD1
        self.sim_status1 = 0          # vStatus1 bitfield
        self.sim_status2 = 0          # vStatus2 bitfield
        
        self.room_temp = 20.0
        self.last_sim_time = time.time()
        self.last_watchdog_feed = time.time()

    def connect(self):
        """Establish serial connection or fallback to simulation if failed/selected."""
        with self.lock:
            if self.sim_active or not self.port:
                log.info("Initializing in SIMULATION mode.")
                self.sim_active = True
                return True
                
            try:
                log.info(f"Connecting to Huber Thermostat on {self.port}...")
                self.ser = serial.Serial(
                    port=self.port,
                    baudrate=self.baudrate,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=self.timeout,
                    xonxoff=False,
                    rtscts=False,
                    dsrdtr=False
                )
                # Flush startup garbage
                self.ser.reset_input_buffer()
                self.ser.reset_output_buffer()
                log.info("Serial connection established successfully.")
                self.sim_active = False
                return True
            except Exception as e:
                log.error(f"Serial connection failed: {e}. Falling back to SIMULATION.")
                self.sim_active = True
                return True

    def disconnect(self):
        """Safely close serial port if open."""
        with self.lock:
            if self.ser and self.ser.is_open:
                try:
                    self.ser.close()
                    log.info("Serial port closed.")
                except Exception as e:
                    log.error(f"Error closing serial port: {e}")
            self.ser = None

    def _encode_temp(self, temp):
        """Convert float temperature to 4-character signed hex string in hundredths of °C."""
        try:
            val_int = int(round(temp * 100))
            # Handle 16-bit two's complement for negative values
            val_hex = format(val_int & 0xFFFF, '04X')
            return val_hex
        except Exception:
            return "0000"

    def _decode_temp(self, hex_str):
        """Convert 4-character hex string to float temperature in °C. Returns None if sensor is missing/faulty."""
        try:
            val = int(hex_str, 16)
            # Handle 16-bit signed integer
            if val >= 0x8000:
                val -= 0x10000
            temp = val / 100.0
            # -151.00 °C (hex C504) means sensor is not connected or faulty
            if temp == -151.0:
                return None
            return temp
        except Exception:
            return None

    def _encode_int(self, val):
        """Convert integer to 4-character hex string."""
        return format(int(val) & 0xFFFF, '04X')

    def _decode_int(self, hex_str):
        """Convert 4-character hex string to integer."""
        try:
            val = int(hex_str, 16)
            if val >= 0x8000:
                val -= 0x10000
            return val
        except Exception:
            return 0

    def send_command(self, addr_hex, val_str, retries=3):
        """
        Send a standard PB command to the thermostat and read the response.
        Implements multiple retries, input buffer resetting, and read line alignment.
        """
        if self.sim_active:
            return self._handle_simulation(addr_hex, val_str)

        addr_hex = addr_hex.upper()
        val_str = val_str.upper()
        cmd = f"{{M{addr_hex}{val_str}\r\n"
        
        for attempt in range(1, retries + 1):
            with self.lock:
                if not self.ser or not self.ser.is_open:
                    self.reconnect_attempts += 1
                    log.warning(f"Serial port offline. Attempting reconnect #{self.reconnect_attempts}...")
                    try:
                        self.ser.open()
                        self.ser.reset_input_buffer()
                    except Exception as e:
                        log.error(f"Reconnection attempt failed: {e}")
                        time.sleep(0.1)
                        continue
                
                try:
                    self.total_transmissions += 1
                    
                    # Reset input buffer before write to ensure synchrony
                    self.ser.reset_input_buffer()
                    
                    # Write command bytes
                    self.ser.write(cmd.encode('ascii'))
                    
                    # Read until newline terminator \n
                    # This aligns correctly even if leading garbage characters are present
                    resp_bytes = self.ser.read_until(b'\n')
                    response = resp_bytes.decode('ascii', errors='ignore').strip()
                    
                    # Validate response format (e.g. {S0007D0)
                    if len(response) == 10 and response.startswith('{') and response[1] == 'S':
                        resp_addr = response[2:4].upper()
                        resp_val = response[4:8].upper()
                        
                        if resp_addr == addr_hex:
                            # Success
                            return resp_val
                            
                    log.warning(f"Attempt {attempt}/{retries} - Malformed response: '{response}' for command '{cmd.strip()}'")
                    self.failed_transmissions += 1
                    
                except Exception as e:
                    log.error(f"Attempt {attempt}/{retries} - Serial transmission error: {e}")
                    self.failed_transmissions += 1
                    
            # Small delay before retry
            time.sleep(0.1)
            
        log.error(f"Command '{cmd.strip()}' failed after {retries} attempts.")
        return None

    def read_temperatures(self):
        """Read setpoint, jacket temperature, and process temperature in one call."""
        sp_hex = self.send_command("00", "****")
        ti_hex = self.send_command("01", "****")
        te_hex = self.send_command("3A", "****") # Using vTProc (0x3A)
        
        if te_hex == "7FFF" or te_hex is None:
            te_hex = self.send_command("07", "****") # Fallback to vTE (0x07)
            
        sp = self._decode_temp(sp_hex) if sp_hex else None
        ti = self._decode_temp(ti_hex) if ti_hex else None
        te = self._decode_temp(te_hex) if te_hex else None
        
        return sp, ti, te

    def set_setpoint(self, temp):
        """Write setpoint value to address 00."""
        val_str = self._encode_temp(temp)
        resp = self.send_command("00", val_str)
        return self._decode_temp(resp) if resp else None

    def read_status(self):
        """Read system control states (active state, control mode, status words)."""
        active_hex = self.send_command("14", "****")
        mode_hex = self.send_command("13", "****")
        err_hex = self.send_command("05", "****")
        warn_hex = self.send_command("06", "****")
        
        active = self._decode_int(active_hex) if active_hex else 0
        mode = self._decode_int(mode_hex) if mode_hex else 0
        error_code = self._decode_int(err_hex) if err_hex else 0
        warning_code = self._decode_int(warn_hex) if warn_hex else 0
        
        # Calculate communication reliability rate
        reliability = 100.0
        if self.total_transmissions > 0:
            reliability = 100.0 * (self.total_transmissions - self.failed_transmissions) / self.total_transmissions
            
        return {
            "active": active == 1,
            "mode": "process" if mode == 1 else "jacket",
            "error_code": error_code,
            "warning_code": warning_code,
            "reliability": round(reliability, 2)
        }

    def set_control_mode(self, mode):
        """Set control mode (0 = jacket, 1 = process)."""
        val = 1 if mode == "process" else 0
        val_str = self._encode_int(val)
        resp = self.send_command("13", val_str)
        return "process" if (self._decode_int(resp) if resp else 0) == 1 else "jacket"

    def set_temp_active(self, active):
        """Start (1) or stop (0) thermoregulation."""
        val = 1 if active else 0
        val_str = self._encode_int(val)
        resp = self.send_command("14", val_str)
        return (self._decode_int(resp) if resp else 0) == 1

    def feed_hardware_watchdog(self, timeout_seconds):
        """Write keep-alive watchdog timer limit (Address 40) in seconds."""
        val_str = self._encode_int(timeout_seconds)
        resp = self.send_command("40", val_str)
        return self._decode_int(resp) if resp else 0

    def clear_errors(self):
        """Send 1 to vError and vWarn to clear active reports."""
        self.send_command("05", "0001")
        self.send_command("06", "0001")

    def update_sim_physics(self):
        """Update simulated temperatures based on heat transfer equations."""
        now = time.time()
        dt = now - self.last_sim_time
        self.last_sim_time = now
        
        # Limit dt to prevent instabilities if CPU is heavily loaded
        dt = min(dt, 2.0)
        
        # Simulated Watchdog checks
        if self.sim_watchdog > 0:
            # Check elapsed time since last watchdog write
            if now - self.last_watchdog_feed > self.sim_watchdog:
                # Watchdog timed out! Trigger simulated fault shutdown
                log.error("SIMULATION WATCHDOG TIMED OUT! Triggering safe shutdown.")
                self.sim_temp_active = 0
                self.sim_error = 88 # Simulated Watchdog error code
                self.sim_watchdog = 0
        
        if not self.sim_temp_active:
            # Thermoregulation is off: both jacket and process drift back to room temperature
            self.sim_jacket_temp += (self.room_temp - self.sim_jacket_temp) * (dt / 120.0)
            self.sim_process_temp += (self.sim_jacket_temp - self.sim_process_temp) * (dt / 200.0)
        else:
            if self.sim_temp_mode == 0:
                # Jacket control mode:
                # Jacket temperature converges directly to the setpoint (tau = 30s)
                self.sim_jacket_temp += (self.sim_setpoint - self.sim_jacket_temp) * (dt / 30.0)
                # Process temperature lags and follows the jacket temperature (tau = 120s)
                self.sim_process_temp += (self.sim_jacket_temp - self.sim_process_temp) * (dt / 120.0)
            else:
                # Process control mode (Cascade control):
                error = self.sim_setpoint - self.sim_process_temp
                kp_cascade = 2.5
                target_jacket = self.sim_setpoint + kp_cascade * error
                
                # Limit the jacket target to protect the reactor (e.g. max delta 15°C from process)
                max_delta = 15.0
                if target_jacket > self.sim_process_temp + max_delta:
                    target_jacket = self.sim_process_temp + max_delta
                elif target_jacket < self.sim_process_temp - max_delta:
                    target_jacket = self.sim_process_temp - max_delta
                    
                target_jacket = max(-30.0, min(150.0, target_jacket))
                
                # Simulated jacket responds to target jacket temperature (tau = 30s)
                self.sim_jacket_temp += (target_jacket - self.sim_jacket_temp) * (dt / 30.0)
                # Simulated process responds to jacket temperature (tau = 90s)
                self.sim_process_temp += (self.sim_jacket_temp - self.sim_process_temp) * (dt / 90.0)

    def _handle_simulation(self, addr_hex, val_str):
        """Simulate Pilot ONE register read/write responses."""
        self.update_sim_physics()
        
        addr = addr_hex.upper()
        write_mode = (val_str != "****")
        
        # 0x00: Setpoint (vSP)
        if addr == "00":
            if write_mode:
                temp = self._decode_temp(val_str)
                if temp is not None:
                    self.sim_setpoint = temp
            return self._encode_temp(self.sim_setpoint)
            
        # 0x01: Jacket Temp (vTI)
        elif addr == "01":
            return self._encode_temp(self.sim_jacket_temp)
            
        # 0x3A or 0x07: Process Temp (vTProc/vTE)
        elif addr in ["3A", "07"]:
            return self._encode_temp(self.sim_process_temp)
            
        # 0x13: Temp Control Mode (vTmpMode)
        elif addr == "13":
            if write_mode:
                self.sim_temp_mode = self._decode_int(val_str)
            return self._encode_int(self.sim_temp_mode)
            
        # 0x14: Temp Control State (vTmpActive)
        elif addr == "14":
            if write_mode:
                self.sim_temp_active = self._decode_int(val_str)
            return self._encode_int(self.sim_temp_active)
            
        # 0x40: Watchdog Time (vWD1)
        elif addr == "40":
            if write_mode:
                self.sim_watchdog = self._decode_int(val_str)
                self.last_watchdog_feed = time.time()
            return self._encode_int(self.sim_watchdog)
            
        # 0x05: Error Code (vError)
        elif addr == "05":
            if write_mode:
                val = self._decode_int(val_str)
                if val == 1: # Reset errors
                    self.sim_error = 0
            return self._encode_int(self.sim_error)
            
        # 0x06: Warning Code (vWarn)
        elif addr == "06":
            if write_mode:
                val = self._decode_int(val_str)
                if val == 1: # Reset warnings
                    self.sim_warn = 0
            return self._encode_int(self.sim_warn)
            
        # 0x0A: Status Word 1 (vStatus1)
        elif addr == "0A":
            status = 0
            if self.sim_temp_active:
                status |= (1 << 0) # Bit 0: control active
                status |= (1 << 1) # Bit 1: circulation active
                status |= (1 << 4) # Bit 4: pump active
            if self.sim_temp_mode == 1:
                status |= (1 << 3) # Bit 3: process control active
            if self.sim_error > 0:
                status |= (1 << 8) # Bit 8: error occurred
            if self.sim_warn > 0:
                status |= (1 << 9) # Bit 9: warning occurred
            return self._encode_int(status)
            
        return "7FFF"
