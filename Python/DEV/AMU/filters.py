# filters.py

class ErrorFilter:
    """
    Minimal belief filter.

    Stub implementation:
    - Accepts configuration
    - Passes error through unchanged
    """

    def __init__(self, cfg=None):
        self.cfg = cfg or {}

    def apply(self, error):
        """
        Shape / filter the raw error.

        For bring-up:
        - No shaping
        - Return error unchanged
        """
        return error