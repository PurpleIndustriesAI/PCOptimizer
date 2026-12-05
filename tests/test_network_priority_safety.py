import unittest
from unittest.mock import Mock
from pc_optimizer import network_priority, netpolicy, netlinks, netmetrics
from pc_optimizer.network_priority import _is_sensitive_multiplayer_game


ROWS = [
    {"InterfaceAlias": "Ethernet", "InterfaceIndex": 9, "InterfaceDescription": "Realtek PCIe GbE Family Controller",
     "MediaType": "802.3", "PhysicalMediaType": "802.3", "Status": "Up", "LinkSpeed": 1000000000,
     "IPv4Address": "192.168.0.161", "PrefixLength": 24, "IPv4DefaultGateway": "192.168.0.1",
     "InterfaceMetric": 25, "AutomaticMetric": "Enabled"},
    {"InterfaceAlias": "Wi-Fi", "InterfaceIndex": 19, "InterfaceDescription": "Intel(R) Wi-Fi 6 AX201 160MHz",
     "MediaType": "Native 802.11", "PhysicalMediaType": "Native 802.11", "Status": "Up", "LinkSpeed": 1200000000,
     "IPv4Address": "192.168.1.20", "PrefixLength": 24, "IPv4DefaultGateway": "192.168.1.1",
     "InterfaceMetric": 25, "AutomaticMetric": "Enabled"},
]


class TestNetworkPrioritySafety(unittest.TestCase):
    def test_sensitive_multiplayer_game_detection(self):
        self.assertTrue(_is_sensitive_multiplayer_game(r"D:\GameData\ProjectReclaimer\Install\project-reclaimer-client-v0.10.1.exe"))
        self.assertTrue(_is_sensitive_multiplayer_game(r"D:\Games\HaloReach\reach renaissance.exe"))
        self.assertTrue(_is_sensitive_multiplayer_game(r"C:\Steam\mcc-win64-shipping.exe"))
        self.assertFalse(_is_sensitive_multiplayer_game(r"D:\SteamLibrary\steamapps\common\GarrysMod\bin\win64\gmod.exe"))
        self.assertFalse(_is_sensitive_multiplayer_game(r"D:\Games\CS2\cs2.exe"))

    def test_apply_bypasses_dscp_for_reclaimer(self):
        runner = Mock()
        manager = network_priority.NetworkPriorityManager(runner=runner)
        manager.restore_qos = Mock(return_value={"status": "restored", "qos_applied": False})
        manager._set_rclone_limit = Mock(return_value={"status": "inactive"})

        result = manager.apply(22220, r"D:\GameData\ProjectReclaimer\Install\project-reclaimer-client-v0.10.1.exe")
        self.assertEqual(result["status"], "bypassed_sensitive_game")
        self.assertFalse(result["qos_applied"])
        self.assertEqual(result["dscp"], 0)
        manager.restore_qos.assert_called_once()
        self.assertEqual(runner.call_count, 0)

    def test_netpolicy_plan_excludes_sensitive_games(self):
        links = netlinks.parse_links(ROWS)
        metrics = {
            "Ethernet": netmetrics.stats([20] * 5),
            "Wi-Fi": netmetrics.stats([30] * 5),
        }
        settings = dict(netpolicy.DEFAULTS, multilink_enabled=True, multilink_mode="prefer_wired", multilink_dscp=True)
        game_endpoints = {
            r"D:\GameData\ProjectReclaimer\Install\project-reclaimer-client-v0.10.1.exe": ["131.241.137.11"],
            r"D:\SteamLibrary\steamapps\common\GarrysMod\bin\win64\gmod.exe": ["192.168.1.50"],
        }
        plan_res = netpolicy.plan(links, metrics, settings, game_endpoints, {})
        self.assertIn(r"D:\SteamLibrary\steamapps\common\GarrysMod\bin\win64\gmod.exe", plan_res["dscp_apps"])
        self.assertNotIn(r"D:\GameData\ProjectReclaimer\Install\project-reclaimer-client-v0.10.1.exe", plan_res["dscp_apps"])


if __name__ == "__main__":
    unittest.main()
