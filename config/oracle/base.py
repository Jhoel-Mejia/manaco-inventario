from django.db.backends.oracle.base import DatabaseWrapper as OracleDatabaseWrapper
from django.db.backends.oracle.introspection import (
    DatabaseIntrospection as OracleIntrospection,
    TableInfo,
)


class DatabaseIntrospection(OracleIntrospection):
    def get_table_list(self, cursor):
        tables = super().get_table_list(cursor)
        history_name = self.identifier_converter("DJANGO_MIGRATIONS")
        if any(table.name == history_name for table in tables):
            return tables

        # MANACO_APP lee el historial mediante un sinónimo local. USER_TABLES
        # solo enumera tablas propias; MigrationRecorder interpreta su ausencia
        # como un historial vacío. Solo incorporamos este objeto de metadatos.
        cursor.execute("""
            SELECT s.synonym_name
            FROM user_synonyms s
            JOIN all_tables t
              ON t.owner = s.table_owner AND t.table_name = s.table_name
            WHERE s.synonym_name = 'DJANGO_MIGRATIONS'
              AND s.table_name = 'DJANGO_MIGRATIONS'
              AND s.db_link IS NULL
        """)
        if cursor.fetchone():
            tables.append(TableInfo(history_name, "t", None))
        return tables


class DatabaseWrapper(OracleDatabaseWrapper):
    introspection_class = DatabaseIntrospection
