class PersistenceError(Exception):
    pass


class DuplicateSubmission(PersistenceError):
    pass
