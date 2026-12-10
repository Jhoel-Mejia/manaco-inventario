CREATE OR REPLACE PACKAGE PKG_CUENTAS AUTHID DEFINER AS
  PROCEDURE crear(p_actor NUMBER, p_almacen NUMBER, p_rol VARCHAR2,
    p_usuario VARCHAR2, p_nombres VARCHAR2, p_apellidos VARCHAR2, p_hash VARCHAR2);
  PROCEDURE asignar(p_actor NUMBER, p_almacen NUMBER, p_rol VARCHAR2, p_usuario VARCHAR2);
  PROCEDURE retirar(p_actor NUMBER, p_almacen NUMBER, p_destino NUMBER);
  PROCEDURE reemitir(p_actor NUMBER, p_almacen NUMBER, p_destino NUMBER, p_hash VARCHAR2);
  PROCEDURE restablecer(p_usuario VARCHAR2, p_hash VARCHAR2);
  PROCEDURE cambiar_clave(p_usuario NUMBER, p_anterior VARCHAR2, p_hash VARCHAR2);
END PKG_CUENTAS;
/
CREATE OR REPLACE PACKAGE BODY PKG_CUENTAS AS
  PROCEDURE exigir_responsable IS
  BEGIN
    IF SYS_CONTEXT('USERENV', 'SESSION_USER') <> SYS_CONTEXT('USERENV', 'CURRENT_USER') THEN
      raise_application_error(-20100, 'Operación reservada al responsable técnico.');
    END IF;
  END;

  PROCEDURE bloquear_almacen(p_almacen NUMBER) IS
    v_activo NUMBER;
  BEGIN
    SELECT ACTIVE INTO v_activo FROM INV_WAREHOUSE WHERE ID = p_almacen FOR UPDATE WAIT 5;
    IF v_activo <> 1 THEN
      raise_application_error(-20100, 'El almacén está inactivo.');
    END IF;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN
      raise_application_error(-20100, 'El almacén indicado no existe.');
  END;

  PROCEDURE autorizar(p_actor NUMBER, p_almacen NUMBER, p_rol VARCHAR2) IS
    v_rol INV_ASSIGNMENT.ROLE%TYPE;
  BEGIN
    IF p_actor IS NULL THEN
      exigir_responsable;
      IF p_rol = 'GERENTE' THEN
        RETURN;
      END IF;
    ELSE
      BEGIN
        SELECT a.ROLE INTO v_rol FROM INV_ASSIGNMENT a
        JOIN AUTH_USER u ON u.ID = a.USER_ID
        WHERE a.USER_ID = p_actor AND a.WAREHOUSE_ID = p_almacen AND u.IS_ACTIVE = 1
        AND NOT EXISTS (SELECT 1 FROM INV_ACCOUNT_ACTIVATION c WHERE c.USER_ID = u.ID);
      EXCEPTION
        WHEN NO_DATA_FOUND THEN
          v_rol := NULL;
      END;
      IF (v_rol = 'JEFE' AND p_rol IN ('BODEGUERO', 'SUPERVISOR'))
        OR (v_rol = 'GERENTE' AND p_rol = 'JEFE') THEN
        RETURN;
      END IF;
    END IF;
    raise_application_error(-20100, 'No puede gestionar ese rol en este almacén.');
  END;

  FUNCTION buscar_usuario(p_usuario VARCHAR2) RETURN NUMBER IS
    v_destino NUMBER;
  BEGIN
    SELECT ID INTO v_destino FROM AUTH_USER
    WHERE USERNAME = p_usuario AND IS_ACTIVE = 1 AND IS_STAFF = 0 AND IS_SUPERUSER = 0;
    RETURN v_destino;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN
      raise_application_error(-20101, 'No se encontró una cuenta operativa con ese usuario.');
  END;

  PROCEDURE bloquear_usuario(p_usuario NUMBER, p_hash OUT VARCHAR2) IS
  BEGIN
    SELECT PASSWORD INTO p_hash FROM AUTH_USER
    WHERE ID = p_usuario AND IS_ACTIVE = 1 FOR UPDATE WAIT 5;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN
      raise_application_error(-20101, 'La cuenta ya no está activa.');
  END;

  FUNCTION rol_asignado(p_usuario NUMBER, p_almacen NUMBER) RETURN VARCHAR2 IS
    v_rol INV_ASSIGNMENT.ROLE%TYPE;
  BEGIN
    SELECT ROLE INTO v_rol FROM INV_ASSIGNMENT WHERE USER_ID = p_usuario AND WAREHOUSE_ID = p_almacen;
    RETURN v_rol;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN
      raise_application_error(-20102, 'Esta cuenta no tiene acceso al almacén.');
  END;

  PROCEDURE registrar(p_actor NUMBER, p_usuario NUMBER, p_almacen NUMBER, p_rol VARCHAR2, p_accion VARCHAR2) IS
  BEGIN
    INSERT INTO INV_ACCOUNT_EVENT (ACTOR_ID, USER_ID, WAREHOUSE_ID, ROLE, ACTION, TECHNICAL_ACTOR, CREATED_AT)
    VALUES (p_actor, p_usuario, p_almacen, p_rol, p_accion,
      CASE WHEN p_actor IS NULL THEN SUBSTR(SYS_CONTEXT('USERENV', 'OS_USER'), 1, 128) END,
      SYS_EXTRACT_UTC(SYSTIMESTAMP));
  END;

  PROCEDURE guardar_asignacion(p_usuario NUMBER, p_almacen NUMBER, p_rol VARCHAR2) IS
  BEGIN
    INSERT INTO INV_ASSIGNMENT (USER_ID, WAREHOUSE_ID, ROLE) VALUES (p_usuario, p_almacen, p_rol);
  EXCEPTION
    WHEN DUP_VAL_ON_INDEX THEN
      raise_application_error(-20102, 'La cuenta ya tiene un rol en este almacén.');
  END;

  PROCEDURE emitir(p_usuario NUMBER, p_hash VARCHAR2) IS
    v_vence TIMESTAMP := SYS_EXTRACT_UTC(SYSTIMESTAMP) + INTERVAL '24' HOUR;
  BEGIN
    UPDATE AUTH_USER SET PASSWORD = p_hash WHERE ID = p_usuario;
    UPDATE INV_ACCOUNT_ACTIVATION SET EXPIRES_AT = v_vence WHERE USER_ID = p_usuario;
    IF SQL%ROWCOUNT = 0 THEN
      INSERT INTO INV_ACCOUNT_ACTIVATION (USER_ID, EXPIRES_AT) VALUES (p_usuario, v_vence);
    END IF;
  END;

  PROCEDURE crear(p_actor NUMBER, p_almacen NUMBER, p_rol VARCHAR2,
    p_usuario VARCHAR2, p_nombres VARCHAR2, p_apellidos VARCHAR2, p_hash VARCHAR2) IS
    v_destino NUMBER;
    v_existe NUMBER;
  BEGIN
    bloquear_almacen(p_almacen);
    autorizar(p_actor, p_almacen, p_rol);
    SELECT COUNT(*) INTO v_existe FROM AUTH_USER WHERE LOWER(USERNAME) = p_usuario;
    IF v_existe > 0 THEN
      raise_application_error(-20103, 'Ese nombre de usuario ya existe. Use la asignación de una cuenta existente.');
    END IF;
    BEGIN
      INSERT INTO AUTH_USER (USERNAME, FIRST_NAME, LAST_NAME, PASSWORD, IS_ACTIVE,
        IS_STAFF, IS_SUPERUSER, DATE_JOINED)
      VALUES (p_usuario, p_nombres, p_apellidos, p_hash, 1, 0, 0, SYS_EXTRACT_UTC(SYSTIMESTAMP))
      RETURNING ID INTO v_destino;
    EXCEPTION
      WHEN DUP_VAL_ON_INDEX THEN
        raise_application_error(-20103, 'Ese nombre de usuario ya existe. Use la asignación de una cuenta existente.');
    END;
    guardar_asignacion(v_destino, p_almacen, p_rol);
    emitir(v_destino, p_hash);
    registrar(p_actor, v_destino, p_almacen, p_rol, 'ALTA');
  END;

  PROCEDURE asignar(p_actor NUMBER, p_almacen NUMBER, p_rol VARCHAR2, p_usuario VARCHAR2) IS
    v_destino NUMBER;
    v_hash AUTH_USER.PASSWORD%TYPE;
  BEGIN
    v_destino := buscar_usuario(p_usuario);
    bloquear_usuario(v_destino, v_hash);
    bloquear_almacen(p_almacen);
    autorizar(p_actor, p_almacen, p_rol);
    guardar_asignacion(v_destino, p_almacen, p_rol);
    registrar(p_actor, v_destino, p_almacen, p_rol, 'ASIGNACION');
  END;

  PROCEDURE retirar(p_actor NUMBER, p_almacen NUMBER, p_destino NUMBER) IS
    v_rol INV_ASSIGNMENT.ROLE%TYPE;
    v_hash AUTH_USER.PASSWORD%TYPE;
  BEGIN
    bloquear_usuario(p_destino, v_hash);
    bloquear_almacen(p_almacen);
    v_rol := rol_asignado(p_destino, p_almacen);
    autorizar(p_actor, p_almacen, v_rol);
    DELETE FROM INV_ASSIGNMENT WHERE USER_ID = p_destino AND WAREHOUSE_ID = p_almacen;
    registrar(p_actor, p_destino, p_almacen, v_rol, 'BAJA');
  END;

  PROCEDURE reemitir(p_actor NUMBER, p_almacen NUMBER, p_destino NUMBER, p_hash VARCHAR2) IS
    v_rol INV_ASSIGNMENT.ROLE%TYPE;
    v_hash AUTH_USER.PASSWORD%TYPE;
    v_asignaciones NUMBER;
    v_pendiente NUMBER;
  BEGIN
    bloquear_usuario(p_destino, v_hash);
    bloquear_almacen(p_almacen);
    v_rol := rol_asignado(p_destino, p_almacen);
    autorizar(p_actor, p_almacen, v_rol);
    SELECT COUNT(*) INTO v_asignaciones FROM INV_ASSIGNMENT WHERE USER_ID = p_destino;
    SELECT COUNT(*) INTO v_pendiente FROM INV_ACCOUNT_ACTIVATION WHERE USER_ID = p_destino;
    IF v_asignaciones <> 1 OR v_pendiente <> 1 THEN
      raise_application_error(-20104, 'Solicite el restablecimiento de esta cuenta al responsable técnico.');
    END IF;
    emitir(p_destino, p_hash);
    registrar(p_actor, p_destino, p_almacen, v_rol, 'REEMISION');
  END;

  PROCEDURE restablecer(p_usuario VARCHAR2, p_hash VARCHAR2) IS
    v_destino NUMBER;
    v_hash AUTH_USER.PASSWORD%TYPE;
  BEGIN
    exigir_responsable;
    v_destino := buscar_usuario(p_usuario);
    bloquear_usuario(v_destino, v_hash);
    emitir(v_destino, p_hash);
    registrar(NULL, v_destino, NULL, NULL, 'RESTABLECIMIENTO');
  END;

  PROCEDURE cambiar_clave(p_usuario NUMBER, p_anterior VARCHAR2, p_hash VARCHAR2) IS
    v_hash AUTH_USER.PASSWORD%TYPE;
    v_vence TIMESTAMP;
  BEGIN
    bloquear_usuario(p_usuario, v_hash);
    IF p_anterior IS NULL OR v_hash IS NULL OR v_hash <> p_anterior THEN
      raise_application_error(-20105, 'Tu contraseña cambió. Vuelve a iniciar sesión.');
    END IF;
    BEGIN
      SELECT EXPIRES_AT INTO v_vence FROM INV_ACCOUNT_ACTIVATION WHERE USER_ID = p_usuario;
    EXCEPTION
      WHEN NO_DATA_FOUND THEN
        v_vence := NULL;
    END;
    IF v_vence <= SYS_EXTRACT_UTC(SYSTIMESTAMP) THEN
      raise_application_error(-20106, 'La clave temporal venció. Solicita una nueva.');
    END IF;
    UPDATE AUTH_USER SET PASSWORD = p_hash WHERE ID = p_usuario;
    IF v_vence IS NOT NULL THEN
      DELETE FROM INV_ACCOUNT_ACTIVATION WHERE USER_ID = p_usuario;
      registrar(p_usuario, p_usuario, NULL, NULL, 'ACTIVACION');
    END IF;
  END;
END PKG_CUENTAS;
/
