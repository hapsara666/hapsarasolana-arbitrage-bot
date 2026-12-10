import asyncio, json, unittest
from unittest.mock import AsyncMock
from solana_rpc_websocket import DEFAULT_PROGRAMS, _next_matching_ack, handle_notification, is_pool_creation_candidate, selected_programs

class SolanaRpcWebSocketTests(unittest.TestCase):
    def test_default_programs_cover_requested_venues(self):
        names=" ".join(DEFAULT_PROGRAMS).lower()
        for term in ("raydium","orca","meteora","pump.fun","pumpswap","phoenix","openbook","lifinity"):
            self.assertIn(term,names)
    def test_pool_creation_hints(self):
        self.assertTrue(is_pool_creation_candidate(["Program log: Instruction: InitializePool"]))
    def test_meteora_dbc_virtual_pool_initializers_are_candidates(self):
        self.assertTrue(is_pool_creation_candidate([
            "Program log: Instruction: InitializeVirtualPoolWithSplToken"
        ]))
        self.assertTrue(is_pool_creation_candidate([
            "Program log: Instruction: InitializeVirtualPoolWithToken2022"
        ]))
    def test_meteora_dbc_virtual_pool_initializers_are_candidates(self):
        self.assertTrue(is_pool_creation_candidate([
            "Program log: Instruction: InitializeVirtualPoolWithSplToken"
        ]))
        self.assertTrue(is_pool_creation_candidate([
            "Program log: Instruction: InitializeVirtualPoolWithToken2022"
        ]))
        self.assertTrue(is_pool_creation_candidate(["initialize_lb_pair"]))
    def test_unrelated_logs(self): self.assertFalse(is_pool_creation_candidate(["Instruction: Swap"]))
    def test_override_parser(self):
        self.assertEqual(selected_programs("Test DEX=Program111,Other=Program222"),{"Test DEX":"Program111","Other":"Program222"})
    def test_notification_candidate(self):
        msg={"params":{"result":{"context":{"slot":123},"value":{"signature":"sig123","logs":["InitializePool"]}}}}
        out=handle_notification(msg,"Test")
        self.assertEqual(out["signature"],"sig123"); self.assertTrue(out["candidate_pool_creation"])
    def test_non_candidate_hidden(self):
        msg={"params":{"result":{"context":{"slot":1},"value":{"signature":"sig","logs":["Swap"]}}}}
        self.assertIsNone(handle_notification(msg,"Test"))
    def test_ack_matches_id_and_queues_early_notification(self):
        async def run():
            ws=type("FakeWS",(),{})()
            ws.recv=AsyncMock(side_effect=[
                json.dumps({"jsonrpc":"2.0","method":"logsNotification","params":{"subscription":77,"result":{}}}),
                json.dumps({"jsonrpc":"2.0","id":2,"result":88})])
            ack,queued=await _next_matching_ack(ws,2,1)
            self.assertEqual(ack["result"],88); self.assertEqual(len(queued),1)
        asyncio.run(run())
if __name__=="__main__": unittest.main()
