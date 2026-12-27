"""Archive client for integration tests."""

import os

from core.sevenzip import SevenZipEntry


class FakeSevenZipClient:
    def __init__(self, members):
        self.members = members
        self.calls = []

    def list_members(self, _archive_path):
        self.calls.append("list")
        return [SevenZipEntry(name, len(data))
                for name, data in self.members.items()]

    def extract_all(self, _archive_path, output_dir):
        self.calls.append("extract")
        for name, data in self.members.items():
            target = os.path.join(
                output_dir, *name.replace("\\", "/").split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as stream:
                stream.write(data)
