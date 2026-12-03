#  controller.py

class ControlCommand:
    def __init__(self, linear_v=0.0, angular_v=0.0):
        self.linear_v = linear_v
        self.angular_v = angular_v


class Controller:
    """
    Translates intent + belief into motion commands.

    Stub implementation:
    - Accepts configuration
    - No motors wired yet
    """

    def __init__(self, cfg=None):
        self.cfg = cfg or {}
        self._last_command = ControlCommand(0.0, 0.0)

    def step(self, intent, belief):
        """
        Decide what command *would* be issued.
        """
        self._last_command = ControlCommand(0.0, 0.0)
        return self._last_command

    def actuate(self, belief):
        """
        Apply the last command to hardware.

        Stub:
        - No-op (no motor driver yet)
        """
        return