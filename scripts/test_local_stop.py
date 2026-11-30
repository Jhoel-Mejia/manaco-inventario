"""Prueba del apagado sin ejecutar Podman ni abrir la base real."""
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch, Mock

SPEC = importlib.util.spec_from_file_location("manaco_local", Path(__file__).with_name("local.py"))
local = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(local)


class LocalStopTests(unittest.TestCase):
    def test_stop_waits_without_forced_kill(self):
        with patch.object(local.sys, "argv", ["local.py", "db-stop"]), patch.object(local.subprocess, "run") as run:
            local.main()
        run.assert_called_once_with(
            ["podman", "stop", "--time", "-1", "manaco-oracle-i1"], check=True
        )

    def test_stop_failure_is_not_reported_as_success(self):
        with patch.object(local.sys, "argv", ["local.py", "db-stop"]), patch.object(
            local.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "podman")
        ), self.assertRaises(subprocess.CalledProcessError):
            local.main()


class ServeDefensePolicyTests(unittest.TestCase):
    def test_exact_tunnel_policy(self):
        hosts, origins = local.build_defense_env_values(["192.168.1.2", "192.168.1.2"], public_url="https://demo-abc.trycloudflare.com")
        self.assertEqual(hosts, "127.0.0.1,localhost,[::1],192.168.1.2,demo-abc.trycloudflare.com")
        self.assertIn("https://demo-abc.trycloudflare.com", origins.split(","))
        self.assertNotIn("*", hosts + origins)

    def test_lan_policy(self):
        hosts, origins = local.build_defense_env_values(["10.0.0.2"])
        self.assertEqual(hosts, "127.0.0.1,localhost,[::1],10.0.0.2")
        self.assertEqual(origins, "http://127.0.0.1:8000,http://localhost:8000,http://10.0.0.2:8000")

    def test_defense_drains_stderr_and_stops_tunnel(self):
        from io import StringIO
        process = Mock()
        process.stderr = StringIO("https://demo-abc.trycloudflare.com\n" + "discarded log\n" * 5000)
        process.poll.return_value = None
        with patch.object(local, "get_local_ips", return_value=["192.168.1.2"]), \
             patch.object(local, "environment", return_value={}), \
             patch("shutil.which", return_value="/fake/cloudflared"), \
             patch.object(local.subprocess, "Popen", return_value=process) as popen, \
             patch.object(local.subprocess, "run") as run, \
             patch("sys.stdout", new_callable=StringIO):
            local.serve_defense()
        self.assertEqual(popen.call_args.kwargs["stdout"], subprocess.DEVNULL)
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["DJANGO_DEBUG"], "false")
        self.assertNotIn("*", env["DJANGO_ALLOWED_HOSTS"] + env["DJANGO_CSRF_ORIGINS"])
        self.assertIn("--insecure", run.call_args.args[0])
        self.assertEqual(process.stderr.read(), "")
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=3)

    def test_qr_matrix_is_populated(self):
        qr = local.render_terminal_qr("https://demo-abc.trycloudflare.com")
        self.assertGreater(len(qr.splitlines()), 20)
        self.assertIn("██", qr)


if __name__ == "__main__":
    unittest.main()
