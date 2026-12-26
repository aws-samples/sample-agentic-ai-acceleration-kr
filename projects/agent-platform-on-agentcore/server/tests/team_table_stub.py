"""Shared stand-in for TeamRepository: a dict of rows and an audit list."""


from threading import Lock


class Table:
    def __init__(self, fail=False):
        self.lock = Lock()
        self.rows = {}
        self.audit = []
        self.items = {}
        self.fail = fail
        # `consistent` of each list_items call, in order.
        self.list_reads = []

    def _check(self):
        if self.fail:
            raise RuntimeError("table down")

    def list_teams(self):
        self._check()
        return [dict(r) for r in self.rows.values()]

    def get_team(self, name):
        self._check()
        return dict(self.rows[name]) if name in self.rows else None

    def put_team(self, item):
        self._check()
        self.rows[item["name"]] = dict(item)

    def delete_team(self, name):
        self._check()
        self.rows.pop(name, None)

    def get_item(self, pk, sk, *, consistent=False):
        self._check()
        item = self.items.get((pk, sk))
        return dict(item) if item else None

    def put_item(self, pk, sk, fields):
        self._check()
        self.items[(pk, sk)] = {k: v for k, v in fields.items() if v is not None}

    def delete_item(self, pk, sk):
        self._check()
        self.items.pop((pk, sk), None)

    def compare_item(self, pk, sk, expected, fields):
        with self.lock:
            row = self.get_item(pk, sk)
            if (row is None) != (expected is None):
                return False
            if any(row.get(k) != v for k, v in (expected or {}).items()):
                return False
            if fields is None:
                self.delete_item(pk, sk)
            else:
                self.put_item(pk, sk, fields)
            return True

    def commit_tool_policy(self, changes, previous_generation):
        with self.lock:
            state = self.get_item("GOVERNANCE", "platform-forbid") or {}
            assert state.get("generation") == previous_generation
            generation = (previous_generation or 0) + 1
            for tool, fields in changes:
                if fields is None:
                    self.delete_item("TOOL", tool)
                else:
                    self.put_item("TOOL", tool, fields)
            self.put_item("GOVERNANCE", "platform-forbid", {"generation": generation})
            return generation

    def list_items(self, pk, prefix="", consistent=False):
        self._check()
        self.list_reads.append(consistent)
        return {sk: dict(v) for (p, sk), v in self.items.items() if p == pk and sk.startswith(prefix)}

    def append_audit(self, entry):
        self.audit.append(entry)

    def list_audit(self, month, start_iso, end_iso):
        return [e for e in self.audit if start_iso <= e["at"] <= end_iso]


def seed(table, roles, managed_by="platform"):
    """Ready rows, one per name => execution role ARN, as the Organization page
    (or an external stack, with another managed_by) would have left them."""
    for name, role in roles.items():
        table.put_team({"name": name, "label": name, "execution_role_arn": role,
                        "managed_by": managed_by, "status": "ready"})
    return table
