import time
import logging

class RampManager:
    """
    Manages programmatic multi-phase temperature profiles.
    Each phase includes a target setpoint, duration, control mode (jacket/process),
    and phase-specific safety parameters (tmax, delta_t_max).
    """
    def __init__(self):
        self.phases = []            # List of dicts: {"type": "ramp"|"soak"|"step", "target_temp": float, "duration": float, "control_mode": "process"|"jacket", "tmax": float, "delta_t_max": float}
        self.status = "inactive"    # "inactive", "running", "paused", "completed"
        self.current_phase_idx = -1
        
        self.phase_start_time = None
        self.phase_elapsed_offset = 0.0  # Used to resume after pause
        self.phase_start_temp = 20.0
        
        self.active_setpoint = 20.0

    def load_program(self, phases):
        """Load a new list of temperature phases with safety parameters and reset program state."""
        self.phases = []
        for phase in phases:
            self.phases.append({
                "type": phase["type"],
                "target_temp": float(phase["target_temp"]),
                "duration": float(phase["duration"]),
                "control_mode": phase.get("control_mode", "process"),
                "tmax": float(phase.get("tmax", 100.0)),
                "delta_t_max": float(phase.get("delta_t_max", 25.0))
            })
        self.status = "inactive"
        self.current_phase_idx = -1
        self.phase_start_time = None
        self.phase_elapsed_offset = 0.0
        logging.info(f"Loaded program with {len(self.phases)} phases.")

    def start(self, current_temp):
        """Start the loaded program using the current temperature as the starting point."""
        if not self.phases:
            logging.warning("Cannot start: no phases loaded.")
            return False
            
        self.status = "running"
        self.current_phase_idx = 0
        self.phase_start_time = time.time()
        self.phase_elapsed_offset = 0.0
        self.phase_start_temp = current_temp
        self.active_setpoint = current_temp
        logging.info(f"Program started. Initial temperature: {current_temp:.2f}°C")
        return True

    def pause(self):
        """Pause the execution of the program."""
        if self.status == "running":
            self.status = "paused"
            # Save the elapsed time in the current phase
            if self.phase_start_time:
                self.phase_elapsed_offset += time.time() - self.phase_start_time
            self.phase_start_time = None
            logging.info("Program paused.")
            return True
        return False

    def resume(self):
        """Resume the paused program."""
        if self.status == "paused":
            self.status = "running"
            self.phase_start_time = time.time()
            logging.info("Program resumed.")
            return True
        return False

    def stop(self):
        """Stop/cancel the program execution."""
        self.status = "inactive"
        self.current_phase_idx = -1
        self.phase_start_time = None
        self.phase_elapsed_offset = 0.0
        logging.info("Program stopped.")

    def update(self, thermostat, current_temp):
        """
        Periodically updates the program execution.
        Interpolates setpoint and writes it to the thermostat.
        """
        if self.status != "running":
            return self.get_status()

        # Safely obtain active phase details
        if self.current_phase_idx < 0 or self.current_phase_idx >= len(self.phases):
            self.status = "completed"
            self.current_phase_idx = -1
            self.phase_start_time = None
            logging.info("Program finished (no phases left).")
            return self.get_status()

        phase = self.phases[self.current_phase_idx]
        duration_seconds = phase["duration"] * 60.0
        target_temp = phase["target_temp"]
        phase_type = phase["type"]
        
        # Calculate time elapsed in the current phase
        now = time.time()
        elapsed_seconds = self.phase_elapsed_offset
        if self.phase_start_time:
            elapsed_seconds += now - self.phase_start_time
            
        # Check if current phase is finished
        if elapsed_seconds >= duration_seconds:
            # Transition to the next phase
            logging.info(f"Phase {self.current_phase_idx + 1} completed.")
            self.current_phase_idx += 1
            
            if self.current_phase_idx >= len(self.phases):
                # Program finished
                self.status = "completed"
                self.current_phase_idx = -1
                self.phase_start_time = None
                logging.info("Program execution completed.")
                return self.get_status()
            else:
                # Setup next phase
                self.phase_start_time = now
                self.phase_elapsed_offset = 0.0
                self.phase_start_temp = self.active_setpoint  # Next phase starts from current calculated setpoint
                # Read new phase parameters
                phase = self.phases[self.current_phase_idx]
                duration_seconds = phase["duration"] * 60.0
                target_temp = phase["target_temp"]
                phase_type = phase["type"]
                elapsed_seconds = 0.0

        # Calculate setpoint interpolation based on phase type
        if phase_type == "step":
            # Direct step to target
            self.active_setpoint = target_temp
        elif phase_type == "soak":
            # Maintain target
            self.active_setpoint = target_temp
        elif phase_type == "ramp":
            # Linear interpolation
            if duration_seconds > 0:
                progress = elapsed_seconds / duration_seconds
                progress = min(1.0, max(0.0, progress))
                self.active_setpoint = self.phase_start_temp + progress * (target_temp - self.phase_start_temp)
            else:
                self.active_setpoint = target_temp
                
        # Send new setpoint to the thermostat
        thermostat.set_setpoint(self.active_setpoint)
        
        return self.get_status(elapsed_seconds, duration_seconds)

    def get_status(self, elapsed_seconds=0.0, total_seconds=0.0):
        """Helper to return current program state."""
        return {
            "status": self.status,
            "current_phase_idx": self.current_phase_idx,
            "phase_elapsed_seconds": elapsed_seconds,
            "phase_total_seconds": total_seconds,
            "active_setpoint": self.active_setpoint,
            "phases_total": len(self.phases)
        }
