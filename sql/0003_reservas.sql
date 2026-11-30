CREATE OR REPLACE PACKAGE PKG_INVENTARIO AUTHID DEFINER AS
  FUNCTION disponible(p_lote NUMBER, p_ubicacion NUMBER) RETURN NUMBER;
  PROCEDURE ajustar_reservado(
    p_usuario NUMBER, p_almacen NUMBER, p_producto NUMBER, p_lote NUMBER,
    p_ubicacion NUMBER, p_delta NUMBER, p_reservado OUT NUMBER);
  PROCEDURE registrar_movimiento(
    p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_lote NUMBER, p_ubicacion NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_costo NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER);
END PKG_INVENTARIO;
/
CREATE OR REPLACE PACKAGE BODY PKG_INVENTARIO AS
  FUNCTION disponible(p_lote NUMBER, p_ubicacion NUMBER) RETURN NUMBER IS
    v_libre NUMBER;
  BEGIN
    SELECT CASE WHEN l.QUALITY <> 'APTO'
      OR (l.EXPIRES_ON IS NOT NULL AND l.EXPIRES_ON <= TRUNC(CAST(SYSTIMESTAMP AT TIME ZONE 'America/La_Paz' AS DATE)))
      THEN 0 ELSE b.QUANTITY - b.RESERVED END INTO v_libre
    FROM INV_BALANCE b JOIN INV_LOT l ON l.ID = b.LOT_ID
    WHERE b.LOT_ID = p_lote AND b.LOCATION_ID = p_ubicacion;
    RETURN v_libre;
  EXCEPTION WHEN NO_DATA_FOUND THEN RETURN 0;
  END;

  PROCEDURE ajustar_reservado(
    p_usuario NUMBER, p_almacen NUMBER, p_producto NUMBER, p_lote NUMBER,
    p_ubicacion NUMBER, p_delta NUMBER, p_reservado OUT NUMBER) IS
    v_local NUMBER; v_activa NUMBER; v_lote_producto NUMBER; v_paso NUMBER;
    v_producto_activo NUMBER; v_calidad VARCHAR2(16); v_vence DATE;
    v_cantidad NUMBER; v_reservada NUMBER; v_nueva NUMBER; v_total_cant NUMBER; v_total_valor NUMBER;
  BEGIN
    SAVEPOINT inicio_reserva;
    IF PKG_ACCESO.puede_operar(p_usuario, p_almacen, 1) <> 1 THEN
      RAISE_APPLICATION_ERROR(-20031, 'No tiene permiso para reservar en este almacén.');
    END IF;
    IF p_delta IS NULL OR p_delta = 0 OR ABS(p_delta) >= 10000000000 OR p_delta <> ROUND(p_delta, 4) THEN
      RAISE_APPLICATION_ERROR(-20032, 'La cantidad reservada debe ser distinta de cero y tener hasta cuatro decimales.');
    END IF;
    BEGIN
      SELECT WAREHOUSE_ID, ACTIVE INTO v_local, v_activa FROM INV_LOCATION WHERE ID = p_ubicacion;
      SELECT PRODUCT_ID, QUALITY, EXPIRES_ON INTO v_lote_producto, v_calidad, v_vence FROM INV_LOT WHERE ID = p_lote;
      SELECT QUANTITY_STEP, ACTIVE INTO v_paso, v_producto_activo FROM INV_PRODUCT WHERE ID = p_producto;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20033, 'El producto, lote o ubicación no existen.');
    END;
    IF v_local <> p_almacen OR v_activa <> 1 OR v_producto_activo <> 1 OR v_lote_producto <> p_producto THEN
      RAISE_APPLICATION_ERROR(-20034, 'El producto, lote y ubicación deben pertenecer al almacén activo.');
    END IF;
    IF MOD(ABS(p_delta), v_paso) <> 0 THEN
      RAISE_APPLICATION_ERROR(-20035, 'La cantidad no respeta la unidad del producto.');
    END IF;
    IF p_delta > 0 AND (v_calidad <> 'APTO' OR
      (v_vence IS NOT NULL AND v_vence <= TRUNC(CAST(SYSTIMESTAMP AT TIME ZONE 'America/La_Paz' AS DATE)))) THEN
      RAISE_APPLICATION_ERROR(-20036, 'No se reserva un lote vencido o bloqueado por calidad.');
    END IF;

    -- Mismo orden de bloqueo que registrar_movimiento: valoración y después saldo.
    BEGIN
      INSERT INTO INV_VALUATION (PRODUCT_ID, WAREHOUSE_ID, QUANTITY, TOTAL_VALUE) VALUES (p_producto, p_almacen, 0, 0);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;
    END;
    SELECT QUANTITY, TOTAL_VALUE INTO v_total_cant, v_total_valor FROM INV_VALUATION
      WHERE PRODUCT_ID = p_producto AND WAREHOUSE_ID = p_almacen FOR UPDATE WAIT 5;
    BEGIN
      INSERT INTO INV_BALANCE (LOT_ID, LOCATION_ID, QUANTITY, RESERVED) VALUES (p_lote, p_ubicacion, 0, 0);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;
    END;
    SELECT QUANTITY, RESERVED INTO v_cantidad, v_reservada FROM INV_BALANCE
      WHERE LOT_ID = p_lote AND LOCATION_ID = p_ubicacion FOR UPDATE WAIT 5;
    v_nueva := v_reservada + p_delta;
    IF p_delta > 0 AND v_cantidad - v_reservada < p_delta THEN
      RAISE_APPLICATION_ERROR(-20037, 'Stock disponible insuficiente para reservar.');
    END IF;
    IF v_nueva < 0 THEN
      RAISE_APPLICATION_ERROR(-20038, 'La reserva no puede quedar negativa.');
    END IF;
    IF v_nueva > v_cantidad THEN
      RAISE_APPLICATION_ERROR(-20039, 'La reserva no puede superar el stock físico.');
    END IF;
    UPDATE INV_BALANCE SET RESERVED = v_nueva
      WHERE LOT_ID = p_lote AND LOCATION_ID = p_ubicacion;
    p_reservado := v_nueva;
  EXCEPTION WHEN OTHERS THEN
    ROLLBACK TO inicio_reserva;
    RAISE;
  END;

  PROCEDURE registrar_movimiento(
    p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_lote NUMBER, p_ubicacion NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_costo NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER) IS
    v_producto NUMBER; v_paso NUMBER; v_activo NUMBER; v_perecedero NUMBER;
    v_calidad VARCHAR2(16); v_vence DATE; v_local NUMBER; v_ubic_activa NUMBER;
    v_cantidad NUMBER; v_reservada NUMBER; v_anterior NUMBER; v_nuevo NUMBER;
    v_total_cant NUMBER; v_total_valor NUMBER; v_costo NUMBER; v_importe NUMBER;
    v_huella VARCHAR2(64); v_usuario NUMBER;
  BEGIN
    SAVEPOINT inicio_movimiento;
    IF PKG_ACCESO.puede_operar(p_usuario, p_almacen, 1) <> 1 THEN
      RAISE_APPLICATION_ERROR(-20001, 'No tiene permiso de movimiento en este almacén.');
    END IF;
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 OR p_huella IS NULL OR LENGTH(p_huella) <> 64 THEN
      RAISE_APPLICATION_ERROR(-20002, 'Identificador de operación inválido.');
    END IF;
    IF p_tipo IS NULL OR p_tipo NOT IN ('ENTRADA','SALIDA') OR p_cantidad IS NULL OR p_cantidad <= 0
      OR p_cantidad <> ROUND(p_cantidad, 4) OR p_cantidad >= 10000000000 THEN
      RAISE_APPLICATION_ERROR(-20003, 'La cantidad debe ser positiva y tener como máximo cuatro decimales.');
    END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento)) = 0 OR LENGTH(p_documento) > 60 THEN
      RAISE_APPLICATION_ERROR(-20004, 'Indique un documento de respaldo de hasta 60 caracteres.');
    END IF;
    IF p_tipo = 'ENTRADA' AND (p_costo IS NULL OR p_costo < 0 OR p_costo <> ROUND(p_costo,6)
      OR p_costo >= 1000000000000) THEN
      RAISE_APPLICATION_ERROR(-20005, 'El costo de entrada debe ser válido y no negativo.');
    END IF;
    -- La clave única serializa también dos confirmaciones simultáneas del mismo intento.
    BEGIN
      INSERT INTO INV_OPERATION (KEY, PAYLOAD_HASH, USER_ID) VALUES (p_clave, p_huella, p_usuario);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
      SELECT PAYLOAD_HASH, USER_ID INTO v_huella, v_usuario FROM INV_OPERATION WHERE KEY = p_clave;
      IF v_huella <> p_huella OR v_usuario <> p_usuario THEN
        RAISE_APPLICATION_ERROR(-20006, 'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      SELECT ID INTO p_movimiento FROM INV_MOVEMENT WHERE OPERATION_ID = p_clave;
      RETURN;
    END;

    BEGIN
      SELECT l.PRODUCT_ID, l.QUALITY, l.EXPIRES_ON, p.QUANTITY_STEP, p.ACTIVE, p.PERISHABLE
      INTO v_producto, v_calidad, v_vence, v_paso, v_activo, v_perecedero
      FROM INV_LOT l JOIN INV_PRODUCT p ON p.ID = l.PRODUCT_ID WHERE l.ID = p_lote;
      SELECT WAREHOUSE_ID, ACTIVE INTO v_local, v_ubic_activa FROM INV_LOCATION WHERE ID = p_ubicacion;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20007, 'El lote o la ubicación no existen.');
    END;
    IF v_local <> p_almacen OR v_ubic_activa <> 1 OR v_activo <> 1 THEN
      RAISE_APPLICATION_ERROR(-20008, 'Seleccione un producto y ubicación activos de este almacén.');
    END IF;
    IF MOD(p_cantidad, v_paso) <> 0 THEN
      RAISE_APPLICATION_ERROR(-20009, 'La cantidad no respeta la unidad del producto.');
    END IF;
    IF v_perecedero = 1 AND v_vence IS NULL THEN
      RAISE_APPLICATION_ERROR(-20010, 'El lote perecedero necesita fecha de vencimiento.');
    END IF;
    IF p_tipo = 'SALIDA' AND (v_calidad <> 'APTO' OR
      (v_vence IS NOT NULL AND v_vence <= TRUNC(CAST(SYSTIMESTAMP AT TIME ZONE 'America/La_Paz' AS DATE)))) THEN
      RAISE_APPLICATION_ERROR(-20011, 'No se puede despachar un lote vencido o bloqueado por calidad.');
    END IF;

    -- Orden de bloqueo común: valoración SKU/almacén, después saldo lote/ubicación.
    BEGIN
      INSERT INTO INV_VALUATION (PRODUCT_ID, WAREHOUSE_ID, QUANTITY, TOTAL_VALUE) VALUES (v_producto,p_almacen,0,0);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;
    END;
    SELECT QUANTITY, TOTAL_VALUE INTO v_total_cant, v_total_valor FROM INV_VALUATION
      WHERE PRODUCT_ID = v_producto AND WAREHOUSE_ID = p_almacen FOR UPDATE WAIT 5;
    BEGIN
      INSERT INTO INV_BALANCE (LOT_ID, LOCATION_ID, QUANTITY, RESERVED) VALUES (p_lote,p_ubicacion,0,0);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;
    END;
    SELECT QUANTITY, RESERVED INTO v_cantidad,v_reservada FROM INV_BALANCE
      WHERE LOT_ID = p_lote AND LOCATION_ID = p_ubicacion FOR UPDATE WAIT 5;
    v_anterior := v_cantidad;
    IF p_tipo = 'ENTRADA' THEN
      v_costo := p_costo;
      v_importe := ROUND(p_cantidad * v_costo,6);
      v_nuevo := v_cantidad + p_cantidad;
      v_total_cant := v_total_cant + p_cantidad;
      v_total_valor := v_total_valor + v_importe;
    ELSE
      IF p_cantidad > v_cantidad - v_reservada OR p_cantidad > v_total_cant THEN
        RAISE_APPLICATION_ERROR(-20012, 'Stock disponible insuficiente. Revise cantidad y reservas.');
      END IF;
      v_costo := v_total_valor / v_total_cant;
      v_importe := ROUND(p_cantidad * v_costo,6);
      v_nuevo := v_cantidad - p_cantidad;
      v_total_cant := v_total_cant - p_cantidad;
      IF v_total_cant = 0 THEN v_importe := v_total_valor; END IF;
      v_total_valor := v_total_valor - v_importe;
    END IF;
    UPDATE INV_BALANCE SET QUANTITY = v_nuevo WHERE LOT_ID = p_lote AND LOCATION_ID = p_ubicacion;
    UPDATE INV_VALUATION SET QUANTITY = v_total_cant, TOTAL_VALUE = v_total_valor
      WHERE PRODUCT_ID = v_producto AND WAREHOUSE_ID = p_almacen;
    INSERT INTO INV_MOVEMENT (OPERATION_ID,LOT_ID,LOCATION_ID,USER_ID,KIND,QUANTITY,
      PREVIOUS_QTY,NEXT_QTY,UNIT_COST,TOTAL_COST,WAREHOUSE_QTY,WAREHOUSE_VALUE,DOCUMENT,NOTE,HAPPENED_AT)
      VALUES (p_clave,p_lote,p_ubicacion,p_usuario,p_tipo,p_cantidad,v_anterior,v_nuevo,
      ROUND(v_costo,6),v_importe,v_total_cant,v_total_valor,TRIM(p_documento),p_nota,SYS_EXTRACT_UTC(SYSTIMESTAMP))
      RETURNING ID INTO p_movimiento;
    -- COMMIT corresponde al servicio invocador; ningún paquete confirma parcialmente.
  EXCEPTION WHEN OTHERS THEN
    ROLLBACK TO inicio_movimiento;
    RAISE;
  END;
END PKG_INVENTARIO;
/
