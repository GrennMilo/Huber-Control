import logging

class SafetyManager:
    """
    Monitors process and jacket temperatures against safety constraints.
    Shuts down the thermostat if parameters exceed user-defined limits.
    """
    def __init__(self, tmax=100.0, delta_t_max=25.0, enabled=True):
        self.tmax = tmax
        self.delta_t_max = delta_t_max
        self.enabled = enabled
        self.alarm_active = False
        self.alarm_reason = ""

    def update_limits(self, tmax, delta_t_max, enabled):
        """Update safety parameters dynamically from UI settings."""
        self.tmax = float(tmax)
        self.delta_t_max = float(delta_t_max)
        self.enabled = bool(enabled)
        logging.info(f"Safety limits updated: Tmax={self.tmax}°C, Delta-T={self.delta_t_max}°C, Enabled={self.enabled}")

    def check(self, jacket_temp, process_temp, thermostat):
        """
        Evaluate current temperatures. If a limit is breached, turn off the thermostat.
        Returns (is_safe, error_message).
        """
        if not self.enabled:
            return True, ""

        # Avoid triggering alarms on temporary read failures (None values)
        if jacket_temp is None or process_temp is None:
            return True, ""

        # 1. Tmax check (Process temperature safety limit)
        if process_temp > self.tmax:
            msg = f"Process temperature ({process_temp:.2f}°C) exceeded Tmax limit ({self.tmax}°C)!"
            self._trigger_alarm(msg, thermostat)
            return False, msg

        # 2. Tmax check (Jacket temperature safety limit)
        if jacket_temp > self.tmax:
            msg = f"Jacket temperature ({jacket_temp:.2f}°C) exceeded Tmax limit ({self.tmax}°C)!"
            self._trigger_alarm(msg, thermostat)
            return False, msg

        # 3. Delta-T check (Thermal stress protector)
        delta_t = abs(jacket_temp - process_temp)
        if delta_t > self.delta_t_max:
            msg = f"Delta-T ({delta_t:.2f}°C) exceeded maximum safety limit ({self.delta_t_max}°C)!"
            self._trigger_alarm(msg, thermostat)
            return False, msg

        # Reset alarm state if safe
        if self.alarm_active:
            self.alarm_active = False
            self.alarm_reason = ""

        return True, ""

    def _trigger_alarm(self, reason, thermostat):
        """Perform safety shutdown action."""
        if not self.alarm_active:
            logging.error(f"SAFETY ALARM TRIGGERED: {reason}")
            self.alarm_active = True
            self.alarm_reason = reason
            
            # Immediately turn off thermoregulation
            thermostat.set_temp_active(False)
            
            # If in simulation mode, inject a simulation error code (e.g. 99 for Safety Alarm)
            if thermostat.sim_active:
                thermostat.sim_error = 99
                thermostat.sim_temp_active = 0
