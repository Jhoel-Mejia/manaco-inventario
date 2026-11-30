"""Guardas de recuperación; no inicia contenedores ni utiliza datos personales."""
from decimal import Decimal
import fcntl
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from recovery import (IMAGE, PAYLOAD, SCHEMAS, RecoveryError, digest, scalar,
    main, target_guard, validate_backup)


class RecoveryGuards(unittest.TestCase):
    def backup(self, folder, member="README.md"):
        for name in PAYLOAD - {"project.tar.gz", "oracle.tar.gz"}:
            (folder/name).write_text("synthetic")
        with tarfile.open(folder/"project.tar.gz", "w:gz") as archive:
            info = tarfile.TarInfo(member)
            info.size = 4
            archive.addfile(info, io.BytesIO(b"demo"))
        with tarfile.open(folder/"oracle.tar.gz", "w:gz") as archive:
            info = tarfile.TarInfo("FREE/test.dbf")
            archive.addfile(info,io.BytesIO())
        manifest = {"version":2, "method":"clean-shutdown-volume", "image":IMAGE, "schemas":list(SCHEMAS), "tables":{},
            "files":{name:digest(folder/name) for name in PAYLOAD}}
        (folder/"manifest.json").write_text(json.dumps(manifest))

    def test_corruption_is_rejected_before_any_container_action(self):
        with TemporaryDirectory() as temp, patch("recovery.podman") as podman:
            folder = Path(temp)
            self.backup(folder)
            validate_backup(folder)
            (folder/"oracle.tar.gz").write_bytes(b"changed")
            with self.assertRaisesRegex(RecoveryError,"alterado"):
                validate_backup(folder)
            podman.assert_not_called()

    def test_tar_cannot_escape_recovered_project(self):
        for member in ["../outside", "/absolute"]:
            with self.subTest(member=member), TemporaryDirectory() as temp:
                folder = Path(temp)
                self.backup(folder,member)
                with self.assertRaisesRegex(RecoveryError,"Ruta"):
                    validate_backup(folder)

    def test_payload_symlink_rejected_even_with_matching_hash(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            self.backup(folder)
            (folder/"oracle.tar.gz").unlink()
            (folder/"oracle.tar.gz").symlink_to(folder/"local.json")
            with self.assertRaises(RecoveryError):
                validate_backup(folder)

    def test_source_name_and_source_port_never_reach_podman(self):
        with patch("recovery.podman") as podman:
            for name,volume,port in [("manaco-oracle-i1","manaco-oracle-i1-data",15210),
                    ("manaco-restore-abcdefabcdef","manaco-restore-abcdefabcdef-data",15210)]:
                with self.assertRaises(RecoveryError):
                    target_guard(name,volume,port)
            podman.assert_not_called()

    def test_source_mount_cannot_be_reused_under_a_different_name(self):
        name="manaco-restore-abcdefabcdef"
        volume=name+"-data"
        target={"Config":{"Labels":{"manaco.recovery":"isolated"},"Hostname":name},
            "Mounts":[{"Name":volume,"Source":"/same/source","Destination":"/opt/oracle/oradata"}],
            "NetworkSettings":{"Ports":{"1521/tcp":[{"HostIp":"127.0.0.1","HostPort":"15211"}]}}}
        source={"Mounts":[{"Source":"/same/source"}]}
        with patch("recovery.podman",side_effect=[json.dumps([target]),json.dumps([source])]):
            with self.assertRaisesRegex(RecoveryError,"aislados"):
                target_guard(name,volume,15211)

    def test_fingerprint_preserves_oracle_number_precision(self):
        number="123456789012345678901234567890.123456"
        self.assertEqual(scalar(Decimal(number)),{"number":number})
        self.assertEqual(scalar(Decimal("1000.000")),{"number":"1000"})

    def test_concurrent_recovery_refuses_before_reading_or_writing_backup(self):
        with TemporaryDirectory() as temp:
            folder=Path(temp)
            with (folder/"recovery.lock").open("w") as lock:
                fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
                with patch("recovery.RUNTIME",folder), patch("sys.argv",["recovery.py","verify","missing"]):
                    with self.assertRaisesRegex(SystemExit,"Ya hay una operación"):
                        main()


if __name__=="__main__":
    unittest.main()
