"""Exportación documental de solo lectura, compatible con Oracle sin XDB."""
import argparse
import json
import re
import oracledb
from local import PRESENTATION, ROOT, STANDARD, environment


def quoted(value):
    return '"' + value.replace('"', '""') + '"'


def export(target_database=STANDARD):
    env = environment("owner", target_database)
    target = ROOT / "docs/defensa/base-de-datos-completa.sql"
    target.parent.mkdir(parents=True, exist_ok=True)
    inventory, parts = {}, []
    with oracledb.connect(user=env["ORACLE_USER"], password=env["ORACLE_PASSWORD"],
                         dsn=env["ORACLE_DSN"]) as connection:
        cur = connection.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        def rows(sql, **binds):
            cur.execute(sql, binds)
            return cur.fetchall()
        assert rows("SELECT USER FROM DUAL")[0][0] == "MANACO_OWNER"
        inventory["objetos"] = rows("SELECT object_type,object_name,status FROM user_objects ORDER BY object_type,object_name")
        supported={"TABLE","INDEX","LOB","SEQUENCE","PACKAGE","PACKAGE BODY","FUNCTION","PROCEDURE","TRIGGER"}
        unsupported={r[0] for r in inventory["objetos"]}-supported
        if unsupported:
            raise RuntimeError("Tipos de objeto adicionales que requieren ampliar la exportación: "+", ".join(sorted(unsupported)))
        tables = [r[0] for r in rows("SELECT table_name FROM user_tables ORDER BY table_name")]
        identities = {r[0]:r[1:] for r in rows("SELECT table_name,column_name,generation_type,sequence_name,identity_options FROM user_tab_identity_cols")}
        inventory["identidades"] = identities
        columns = rows("""SELECT table_name,column_name,data_type,data_length,char_length,
                         char_used,data_precision,data_scale,nullable,data_default,
                         default_on_null,virtual_column FROM user_tab_cols WHERE hidden_column='NO' ORDER BY table_name,column_id""")
        inventory["columnas"] = columns
        for table in tables:
            definitions = []
            for t,col,typ,length,charlen,charused,prec,scale,nullable,default,onnull,virtual in columns:
                if t != table:
                    continue
                datatype = typ
                if typ in ("VARCHAR2","CHAR"):
                    datatype += "("+str(charlen if charused=="C" else length)+(" CHAR" if charused=="C" else " BYTE")+")"
                elif typ in ("NVARCHAR2","NCHAR","RAW"):
                    datatype += "("+str(charlen if typ!="RAW" else length)+")"
                elif typ == "NUMBER" and (prec is not None or scale is not None):
                    datatype += "("+str(prec if prec is not None else "*")+((","+str(scale)) if scale is not None else "")+")"
                definition = quoted(col)+" "+datatype
                identity=identities.get(table)
                if identity and identity[0] == col:
                    generation=identity[1]
                    if generation=="BY DEFAULT" and onnull=="YES":
                        generation += " ON NULL"
                    options=dict(x.strip().split(": ",1) for x in identity[3].split(", ") if ": " in x)
                    sequence_options = []
                    for key,sqlword in [("START WITH","START WITH"),("INCREMENT BY","INCREMENT BY"),("MIN_VALUE","MINVALUE"),("MAX_VALUE","MAXVALUE")]:
                        if key in options: sequence_options.append(sqlword+" "+options[key])
                    if "CACHE_SIZE" in options:
                        sequence_options.append("CACHE "+options["CACHE_SIZE"] if int(options["CACHE_SIZE"])>0 else "NOCACHE")
                    sequence_options.append("CYCLE" if options.get("CYCLE_FLAG")=="Y" else "NOCYCLE")
                    sequence_options.append("ORDER" if options.get("ORDER_FLAG")=="Y" else "NOORDER")
                    definition += " GENERATED "+generation+" AS IDENTITY ("+" ".join(sequence_options)+")"
                elif virtual=="YES":
                    definition=quoted(col)+" GENERATED ALWAYS AS ("+default.strip()+") VIRTUAL"
                elif default:
                    definition += " DEFAULT "+("ON NULL " if onnull=="YES" else "")+default.strip()
                if nullable=="N" and not (identity and identity[0]==col):
                    definition += " NOT NULL"
                definitions.append(definition)
            parts.append("CREATE TABLE "+quoted(table)+" (\n  "+",\n  ".join(definitions)+"\n);\n")
        constraints = rows("""SELECT table_name,constraint_name,constraint_type,r_constraint_name,
                     delete_rule,status,deferrable,deferred,validated,index_name,search_condition
                     FROM user_constraints ORDER BY table_name,constraint_type,constraint_name""")
        ccols = rows("SELECT constraint_name,column_name,position FROM user_cons_columns ORDER BY constraint_name,position")
        inventory["restricciones"] = constraints
        inventory["columnas_restricciones"] = ccols
        colmap = {}
        for name,col,pos in ccols: colmap.setdefault(name,[]).append(quoted(col))
        cmap = {r[1]:r for r in constraints}
        indices = rows("SELECT index_name,table_name,uniqueness,index_type FROM user_indexes WHERE index_type<>'LOB' ORDER BY index_name")
        inventory["indices"] = indices
        for name,table,unique,typ in indices:
            icols=rows("SELECT column_name,descend,column_position FROM user_ind_columns WHERE index_name=:name ORDER BY column_position",name=name)
            expressions={pos:expr for pos,expr in rows("SELECT column_position,column_expression FROM user_ind_expressions WHERE index_name=:name",name=name)}
            sqlcols=[(expressions.get(pos) or quoted(col))+(" DESC" if desc=="DESC" else "") for col,desc,pos in icols]
            parts.append("CREATE "+("UNIQUE " if unique=="UNIQUE" else "")+"INDEX "+quoted(name)+" ON "+quoted(table)+" ("+", ".join(sqlcols)+");\n")
        for kind in ["P","U","C","R"]:
            for table,name,typ,reference,delete,status,deferrable,deferred,validated,index,condition in constraints:
                if typ != kind: continue
                if kind in ("P","U"):
                    body=("PRIMARY KEY" if kind=="P" else "UNIQUE")+" ("+", ".join(colmap[name])+")"
                elif kind=="C":
                    # Column NOT NULL constraints are represented above.
                    if condition and re.fullmatch(r'"[^"]+" IS NOT NULL', condition.strip()):
                        continue
                    body="CHECK ("+condition+")"
                else:
                    parent=cmap[reference]
                    body="FOREIGN KEY ("+", ".join(colmap[name])+") REFERENCES "+quoted(parent[0])+" ("+", ".join(colmap[reference])+")"
                    if delete in ("CASCADE","SET NULL"):body+=" ON DELETE "+delete
                body += " DEFERRABLE" if deferrable=="DEFERRABLE" else " NOT DEFERRABLE"
                if deferrable=="DEFERRABLE":body+=" INITIALLY "+deferred
                if kind in ("P","U") and index: body+=" USING INDEX "+quoted(index)
                body += " "+("ENABLE" if status=="ENABLED" else "DISABLE")
                body += " "+("VALIDATE" if validated=="VALIDATED" else "NOVALIDATE")
                parts.append("ALTER TABLE "+quoted(table)+" ADD CONSTRAINT "+quoted(name)+" "+body+";\n")
        internal={v[2] for v in identities.values()}
        sequences=rows("SELECT sequence_name,min_value,max_value,increment_by,cycle_flag,order_flag,cache_size FROM user_sequences ORDER BY sequence_name")
        inventory["secuencias"] = sequences
        for name,minimum,maximum,increment,cycle,order,cache in sequences:
            if name in internal:continue
            parts.append("CREATE SEQUENCE "+quoted(name)+" START WITH "+str(minimum)+" MINVALUE "+str(minimum)+" MAXVALUE "+str(maximum)+" INCREMENT BY "+str(increment)+(" CYCLE" if cycle=="Y" else " NOCYCLE")+(" ORDER" if order=="Y" else " NOORDER")+(" CACHE "+str(cache) if cache else " NOCACHE")+";\n")
        for typ in ("PACKAGE","PACKAGE BODY","FUNCTION","PROCEDURE","TRIGGER"):
            objects=rows("SELECT DISTINCT name FROM user_source WHERE type=:typ ORDER BY name",typ=typ)
            for (name,) in objects:
                source="".join(r[0] for r in rows("SELECT text FROM user_source WHERE type=:typ AND name=:name ORDER BY line",typ=typ,name=name))
                parts.append("CREATE OR REPLACE "+source.rstrip()+"\n/\n")
        grants=rows("SELECT table_name,privilege,grantee FROM user_tab_privs_made ORDER BY table_name,grantee,privilege")
        inventory["permisos_objeto"]=grants
        parts.append("-- Los destinatarios de GRANT deben existir; este documento no crea usuarios.")
        for table,priv,grantee in grants:parts.append("GRANT "+priv+" ON "+quoted(table)+" TO "+quoted(grantee)+";")
        grants=rows("SELECT table_name,column_name,privilege,grantee FROM user_col_privs_made ORDER BY table_name,column_name,grantee")
        inventory["permisos_columna"]=grants
        for table,col,priv,grantee in grants:parts.append("GRANT "+priv+" ("+quoted(col)+") ON "+quoted(table)+" TO "+quoted(grantee)+";")
        connection.rollback()
    header = """-- ESTRUCTURA COMPLETA DEL ESQUEMA DE LA APLICACION
-- Lectura del diccionario Oracle de MANACO_OWNER.
-- Sin filas, contrasenas, usuarios, tablespaces ni configuracion privada.
-- Documento para ingenieria inversa. NO ejecutar sobre el esquema operativo.
-- Identidades incluyen sus secuencias internas. Indices LOB son implicitos.
-- Restricciones NOT NULL se declaran en las columnas.
-- Este archivo no sustituye las migraciones ni un respaldo de datos.
SET DEFINE OFF
SET SQLBLANKLINES ON

"""
    target.write_text(header+"\n".join(parts)+"\n")
    (target.parent/"inventario-estructura.json").write_text(json.dumps(inventory,ensure_ascii=False,indent=2,default=str)+"\n")
    print(json.dumps({"tables":len(tables),"indexes":len(indices),"constraints":len(constraints),"sequences":len(sequences),"packages":sum(1 for t,n,s in inventory["objetos"] if t=="PACKAGE"),"columns":len(columns)}))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--presentacion", action="store_true")
    args = parser.parse_args()
    export(PRESENTATION if args.presentacion else STANDARD)
