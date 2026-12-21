class AsyncIOMotorClient:  # never instantiated in tests
    def __init__(self, *a, **k):
        raise RuntimeError("stub: use database.mongo.use_database(fake) in tests")
