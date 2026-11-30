"""Regresión de la detección del historial Oracle, sin crear ni limpiar tablas."""
from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from django.db.backends.oracle.introspection import DatabaseIntrospection as OracleIntrospection, TableInfo

from config.oracle.base import DatabaseIntrospection


class MigrationIntrospectionTests(SimpleTestCase):
    def setUp(self):
        self.introspection = DatabaseIntrospection(Mock())
        self.cursor = Mock()

    def test_history_owned_by_owner_or_test_is_not_duplicated(self):
        tables = [TableInfo("django_migrations", "t", None)]
        with patch.object(OracleIntrospection, "get_table_list", return_value=tables):
            self.assertEqual(self.introspection.get_table_list(self.cursor), tables)
        self.cursor.execute.assert_not_called()

    def test_local_history_synonym_is_visible_to_migration_recorder(self):
        self.cursor.fetchone.return_value = ("DJANGO_MIGRATIONS",)
        with patch.object(OracleIntrospection, "get_table_list", return_value=[]):
            tables = self.introspection.get_table_list(self.cursor)
        self.assertEqual(tables, [TableInfo("django_migrations", "t", None)])

    def test_missing_history_is_not_presented_as_existing(self):
        self.cursor.fetchone.return_value = None
        tables = [TableInfo("other_table", "t", None)]
        with patch.object(OracleIntrospection, "get_table_list", return_value=tables):
            self.assertEqual(self.introspection.get_table_list(self.cursor), tables)

    def test_catalog_query_failure_remains_visible(self):
        self.cursor.execute.side_effect = RuntimeError("Catálogo no accesible")
        with patch.object(OracleIntrospection, "get_table_list", return_value=[]):
            with self.assertRaisesMessage(RuntimeError, "Catálogo no accesible"):
                self.introspection.get_table_list(self.cursor)
