class FloodWait(Exception):
    def __init__(self, value=1):
        super().__init__(f"FloodWait {value}")
        self.value = value
