class EmptyContentStore:
    """Content store that holds no blobs.

    Ticket #5 replaces this with the shared content-addressed store on disk.
    """

    def find(self, digest: str) -> str | None:
        return None
