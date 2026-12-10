import unittest

from protocol_quote_snapshot import (
    ProtocolSnapshot,
    ReadOnlyAccount,
    validate_protocol_snapshot,
)


POOL = "Pool111"
VAULT_X = "VaultX111"
VAULT_Y = "VaultY111"
PROGRAM = "Program111"
TOKEN_PROGRAM = "TokenProgram111"


def snapshot(slot=100, pool_slot=None, include_y=True, owner_x=TOKEN_PROGRAM):
    records = [
        ReadOnlyAccount(POOL, PROGRAM, slot if pool_slot is None else pool_slot, b"pool"),
        ReadOnlyAccount(VAULT_X, owner_x, slot, b"vault-x"),
    ]
    if include_y:
        records.append(ReadOnlyAccount(VAULT_Y, TOKEN_PROGRAM, slot, b"vault-y"))
    return ProtocolSnapshot("example", POOL, slot, tuple(records))


class ProtocolSnapshotValidationTests(unittest.TestCase):
    def validate(self, value, **overrides):
        args = dict(
            expected_protocol="example",
            expected_pool_address=POOL,
            required_accounts=(POOL, VAULT_X, VAULT_Y),
            expected_owners={
                POOL: PROGRAM,
                VAULT_X: TOKEN_PROGRAM,
                VAULT_Y: TOKEN_PROGRAM,
            },
            current_slot=101,
            max_slot_lag=5,
        )
        args.update(overrides)
        return validate_protocol_snapshot(value, **args)

    def test_accepts_complete_single_context_snapshot(self):
        self.validate(snapshot())

    def test_rejects_missing_required_account(self):
        with self.assertRaisesRegex(ValueError, "missing required accounts"):
            self.validate(snapshot(include_y=False))

    def test_rejects_mixed_context_slots(self):
        with self.assertRaisesRegex(ValueError, "do not share one RPC context slot"):
            self.validate(snapshot(pool_slot=99))

    def test_rejects_wrong_account_owner(self):
        with self.assertRaisesRegex(ValueError, "Unexpected account owner"):
            self.validate(snapshot(owner_x="WrongProgram"))

    def test_rejects_stale_snapshot(self):
        with self.assertRaisesRegex(ValueError, "stale"):
            self.validate(snapshot(slot=90), current_slot=101, max_slot_lag=5)

    def test_rejects_future_snapshot(self):
        with self.assertRaisesRegex(ValueError, "ahead"):
            self.validate(snapshot(slot=102), current_slot=101)

    def test_rejects_pool_identity_mismatch(self):
        with self.assertRaisesRegex(ValueError, "Pool address mismatch"):
            self.validate(snapshot(), expected_pool_address="OtherPool")

    def test_rejects_duplicate_account_records(self):
        original = snapshot()
        duplicated = ProtocolSnapshot(
            original.protocol,
            original.pool_address,
            original.context_slot,
            original.accounts + (original.accounts[1],),
        )
        with self.assertRaisesRegex(ValueError, "missing or duplicated"):
            self.validate(duplicated)


if __name__ == "__main__":
    unittest.main()
