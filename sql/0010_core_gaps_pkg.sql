CREATE OR REPLACE PACKAGE PKG_INVENTARIO AUTHID DEFINER AS
  FUNCTION disponible(p_lote NUMBER, p_ubicacion NUMBER) RETURN NUMBER;
  PROCEDURE ajustar_reservado(
    p_usuario NUMBER, p_almacen NUMBER, p_producto NUMBER, p_lote NUMBER,
    p_ubicacion NUMBER, p_delta NUMBER, p_reservado OUT NUMBER);
  PROCEDURE registrar_movimiento(
    p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_lote NUMBER, p_ubicacion NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_costo NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER);
  PROCEDURE reservar_transferencia(p_clave VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_gti NUMBER, p_resultado OUT NUMBER);
  PROCEDURE cancelar_transferencia(p_usuario NUMBER, p_almacen NUMBER, p_gti NUMBER,
    p_motivo VARCHAR2, p_resultado OUT NUMBER);
  PROCEDURE despachar_transferencia(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_gti NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER);
  PROCEDURE recibir_transferencia(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_gti NUMBER, p_cantidad NUMBER, p_ubicacion NUMBER,
    p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER);
  PROCEDURE diferencia_transferencia(p_clave VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_gti NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER, p_documento VARCHAR2, p_motivo VARCHAR2,
    p_resultado OUT NUMBER);
  PROCEDURE crear_transferencia(p_clave VARCHAR2, p_usuario NUMBER, p_origen NUMBER,
    p_destino NUMBER, p_lote NUMBER, p_ubicacion NUMBER, p_cantidad NUMBER,
    p_documento VARCHAR2, p_nota VARCHAR2, p_resultado OUT NUMBER);
  PROCEDURE registrar_disposicion(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_entrega NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_ubicacion NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_resultado OUT NUMBER);
  PROCEDURE resolver_merma(p_usuario NUMBER, p_almacen NUMBER, p_disposicion NUMBER,
    p_decision VARCHAR2, p_motivo VARCHAR2, p_resultado OUT NUMBER);
  PROCEDURE declarar_produccion(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_ot NUMBER, p_cantidad NUMBER, p_documento VARCHAR2,
    p_motivo VARCHAR2, p_consumo_confirmado NUMBER, p_resultado OUT NUMBER);
  PROCEDURE devolver_produccion(p_usuario NUMBER, p_almacen NUMBER, p_declaracion NUMBER,
    p_motivo VARCHAR2, p_resultado OUT NUMBER);
  PROCEDURE recibir_produccion(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_declaracion NUMBER, p_lote_codigo VARCHAR2, p_ubicacion NUMBER,
    p_vence DATE, p_documento VARCHAR2, p_inspeccion VARCHAR2, p_apto NUMBER,
    p_resultado OUT NUMBER);
  PROCEDURE resolver_diferencia_transferencia(p_clave VARCHAR2, p_huella VARCHAR2,
    p_usuario NUMBER, p_almacen NUMBER, p_discrepancia NUMBER, p_decision VARCHAR2,
    p_ubicacion NUMBER, p_documento VARCHAR2, p_motivo VARCHAR2, p_resultado OUT NUMBER);
  PROCEDURE cambiar_calidad_lote(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_lote NUMBER, p_nueva_calidad VARCHAR2, p_documento VARCHAR2,
    p_motivo VARCHAR2, p_resultado OUT NUMBER);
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

  PROCEDURE registrar_movimiento_valorado(
    p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_lote NUMBER, p_ubicacion NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_costo NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER,
    p_importe_exacto NUMBER DEFAULT NULL) IS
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
      v_importe := NVL(p_importe_exacto, ROUND(p_cantidad * v_costo,6));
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

  -- La API pública conserva firma y cálculo; solo el retorno usa importe exacto.
  PROCEDURE registrar_movimiento(
    p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_lote NUMBER, p_ubicacion NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_costo NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER) IS
  BEGIN
    registrar_movimiento_valorado(p_clave,p_huella,p_usuario,p_almacen,p_lote,
      p_ubicacion,p_tipo,p_cantidad,p_costo,p_documento,p_nota,p_movimiento);
  END;

  FUNCTION producto_gti(p_lote NUMBER) RETURN NUMBER IS
    v_producto NUMBER;
  BEGIN
    SELECT PRODUCT_ID INTO v_producto FROM INV_LOT WHERE ID = p_lote;
    RETURN v_producto;
  END;

  PROCEDURE bloquear_gti(p_usuario NUMBER, p_almacen NUMBER, p_gti NUMBER,
    p_accion VARCHAR2, v_gti OUT INV_TRANSFER%ROWTYPE) IS
    v_permiso NUMBER; v_nodo NUMBER;
  BEGIN
    BEGIN
      SELECT * INTO v_gti FROM INV_TRANSFER WHERE ID = p_gti FOR UPDATE WAIT 5;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20040, 'La GTI no existe.');
    END;
    v_nodo := CASE WHEN p_accion IN ('RECIBIR', 'RESOLVER') THEN v_gti.DESTINATION_ID ELSE v_gti.SOURCE_ID END;
    SELECT COUNT(*) INTO v_permiso FROM INV_ASSIGNMENT a
      JOIN AUTH_USER u ON u.ID = a.USER_ID
      JOIN INV_WAREHOUSE w ON w.ID = a.WAREHOUSE_ID
      JOIN INV_WAREHOUSE d ON d.ID = v_gti.DESTINATION_ID
      JOIN INV_WAREHOUSE s ON s.ID = v_gti.SOURCE_ID
      WHERE a.USER_ID = p_usuario AND a.WAREHOUSE_ID = p_almacen
        AND p_almacen = v_nodo AND u.IS_ACTIVE = 1 AND w.ACTIVE = 1 AND d.ACTIVE = 1 AND s.ACTIVE = 1
        AND ((p_accion = 'RESOLVER' AND a.ROLE = 'JEFE')
             OR (p_accion <> 'RESOLVER' AND (a.ROLE = 'BODEGUERO' OR (p_accion = 'CANCELAR' AND a.ROLE = 'JEFE'))));
    IF v_permiso = 0 THEN
      RAISE_APPLICATION_ERROR(-20041, 'No tiene permiso para esta operación en el almacén de la GTI.');
    END IF;
  END;

  FUNCTION movimiento_gti(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_gti NUMBER, p_tipo VARCHAR2) RETURN NUMBER IS
    v_id NUMBER; v_huella VARCHAR2(64); v_usuario NUMBER; v_gti NUMBER; v_tipo VARCHAR2(8);
  BEGIN
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 OR p_huella IS NULL OR LENGTH(p_huella) <> 64 THEN
      RAISE_APPLICATION_ERROR(-20042, 'La confirmación no es válida.');
    END IF;
    BEGIN
      SELECT m.ID, o.PAYLOAD_HASH, o.USER_ID, m.TRANSFER_ID, m.KIND
        INTO v_id, v_huella, v_usuario, v_gti, v_tipo
        FROM INV_OPERATION o JOIN INV_MOVEMENT m ON m.OPERATION_ID = o.KEY WHERE o.KEY = p_clave;
    EXCEPTION WHEN NO_DATA_FOUND THEN RETURN NULL;
    END;
    IF v_huella <> p_huella OR v_usuario <> p_usuario OR v_gti IS NULL OR v_gti <> p_gti OR v_tipo <> p_tipo THEN
      RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para datos diferentes.');
    END IF;
    RETURN v_id;
  END;

  PROCEDURE reservar_transferencia(p_clave VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_gti NUMBER, p_resultado OUT NUMBER) IS
    v_gti INV_TRANSFER%ROWTYPE; v_reservado NUMBER;
  BEGIN
    SAVEPOINT inicio_transferencia;
    bloquear_gti(p_usuario, p_almacen, p_gti, 'DESPACHAR', v_gti);
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 THEN
      RAISE_APPLICATION_ERROR(-20042, 'La confirmación no es válida.');
    END IF;
    p_resultado := v_gti.ID;
    IF v_gti.RESERVE_KEY = p_clave AND v_gti.RESERVED_BY_ID = p_usuario THEN RETURN; END IF;
    IF v_gti.STATUS <> 'PENDIENTE' THEN
      RAISE_APPLICATION_ERROR(-20044, 'Solo se reserva una GTI pendiente.');
    END IF;
    ajustar_reservado(p_usuario, p_almacen, producto_gti(v_gti.LOT_ID),
      v_gti.LOT_ID, v_gti.LOCATION_ID, v_gti.QUANTITY, v_reservado);
    UPDATE INV_TRANSFER SET STATUS = 'RESERVADA', RESERVE_KEY = p_clave,
      RESERVED_BY_ID = p_usuario, RESERVED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP) WHERE ID = p_gti;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_transferencia;
    RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para otra reserva.');
  WHEN OTHERS THEN ROLLBACK TO inicio_transferencia; RAISE;
  END;

  PROCEDURE cancelar_transferencia(p_usuario NUMBER, p_almacen NUMBER, p_gti NUMBER,
    p_motivo VARCHAR2, p_resultado OUT NUMBER) IS
    v_gti INV_TRANSFER%ROWTYPE; v_reservado NUMBER;
  BEGIN
    SAVEPOINT inicio_transferencia;
    bloquear_gti(p_usuario, p_almacen, p_gti, 'CANCELAR', v_gti);
    IF p_motivo IS NULL OR LENGTH(TRIM(p_motivo)) = 0 OR LENGTH(p_motivo) > 240 THEN
      RAISE_APPLICATION_ERROR(-20045, 'Indique un motivo de cancelación de hasta 240 caracteres.');
    END IF;
    p_resultado := p_gti;
    IF v_gti.STATUS = 'CANCELADA' AND v_gti.CANCELLED_BY_ID = p_usuario AND v_gti.CANCEL_REASON = TRIM(p_motivo) THEN RETURN; END IF;
    IF v_gti.STATUS NOT IN ('PENDIENTE','RESERVADA') THEN
      RAISE_APPLICATION_ERROR(-20046, 'Solo se cancela antes del despacho.');
    END IF;
    IF v_gti.STATUS = 'RESERVADA' THEN
      ajustar_reservado(p_usuario, p_almacen, producto_gti(v_gti.LOT_ID),
        v_gti.LOT_ID, v_gti.LOCATION_ID, -v_gti.QUANTITY, v_reservado);
    END IF;
    UPDATE INV_TRANSFER SET STATUS = 'CANCELADA', CANCEL_REASON = TRIM(p_motivo),
      CANCELLED_BY_ID = p_usuario, CANCELLED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP) WHERE ID = p_gti;
  EXCEPTION WHEN OTHERS THEN ROLLBACK TO inicio_transferencia; RAISE;
  END;

  PROCEDURE despachar_transferencia(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_gti NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER) IS
    v_gti INV_TRANSFER%ROWTYPE; v_reservado NUMBER; v_importe NUMBER;
  BEGIN
    SAVEPOINT inicio_transferencia;
    bloquear_gti(p_usuario, p_almacen, p_gti, 'DESPACHAR', v_gti);
    p_movimiento := movimiento_gti(p_clave, p_huella, p_usuario, p_gti, 'SALIDA');
    IF p_movimiento IS NOT NULL THEN RETURN; END IF;
    IF v_gti.STATUS <> 'RESERVADA' THEN
      RAISE_APPLICATION_ERROR(-20047, 'La GTI debe estar reservada para despachar.');
    END IF;
    IF LENGTH(p_nota) > 240 THEN RAISE_APPLICATION_ERROR(-20048, 'La observación admite hasta 240 caracteres.'); END IF;
    ajustar_reservado(p_usuario, p_almacen, producto_gti(v_gti.LOT_ID),
      v_gti.LOT_ID, v_gti.LOCATION_ID, -v_gti.QUANTITY, v_reservado);
    registrar_movimiento(p_clave, p_huella, p_usuario, p_almacen, v_gti.LOT_ID,
      v_gti.LOCATION_ID, 'SALIDA', v_gti.QUANTITY, NULL, p_documento, p_nota, p_movimiento);
    UPDATE INV_MOVEMENT SET TRANSFER_ID = p_gti WHERE ID = p_movimiento;
    SELECT TOTAL_COST INTO v_importe FROM INV_MOVEMENT WHERE ID = p_movimiento;
    UPDATE INV_TRANSFER SET STATUS = 'EN_TRANSITO', DISPATCHED_VALUE = v_importe,
      DISPATCHED_BY_ID = p_usuario, DISPATCHED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP) WHERE ID = p_gti;
  EXCEPTION WHEN OTHERS THEN ROLLBACK TO inicio_transferencia; RAISE;
  END;

  PROCEDURE recibir_transferencia(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_gti NUMBER, p_cantidad NUMBER, p_ubicacion NUMBER,
    p_documento VARCHAR2, p_nota VARCHAR2, p_movimiento OUT NUMBER) IS
    v_gti INV_TRANSFER%ROWTYPE; v_producto NUMBER; v_paso NUMBER; v_activo NUMBER;
    v_local NUMBER; v_ubic_activa NUMBER; v_pendiente NUMBER; v_valor_pendiente NUMBER; v_importe NUMBER;
    v_total_cant NUMBER; v_total_valor NUMBER; v_cantidad NUMBER; v_estado VARCHAR2(20);
  BEGIN
    SAVEPOINT inicio_transferencia;
    bloquear_gti(p_usuario, p_almacen, p_gti, 'RECIBIR', v_gti);
    p_movimiento := movimiento_gti(p_clave, p_huella, p_usuario, p_gti, 'ENTRADA');
    IF p_movimiento IS NOT NULL THEN RETURN; END IF;
    IF v_gti.STATUS <> 'EN_TRANSITO' THEN
      RAISE_APPLICATION_ERROR(-20049, 'La GTI debe estar en tránsito y sin diferencias para recibir.');
    END IF;
    v_pendiente := v_gti.QUANTITY - v_gti.RECEIVED_QUANTITY - v_gti.LOST_QUANTITY;
    v_valor_pendiente := v_gti.DISPATCHED_VALUE - v_gti.RECEIVED_VALUE - v_gti.LOST_VALUE;
    IF p_cantidad IS NULL OR p_cantidad <= 0 OR p_cantidad > v_pendiente OR p_cantidad <> ROUND(p_cantidad,4) THEN
      RAISE_APPLICATION_ERROR(-20050, 'La cantidad recibida debe ser positiva y no superar el pendiente en tránsito.');
    END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento)) = 0 OR LENGTH(p_documento) > 60 OR LENGTH(p_nota) > 240 THEN
      RAISE_APPLICATION_ERROR(-20051, 'Indique un documento de hasta 60 caracteres y una observación de hasta 240.');
    END IF;
    v_producto := producto_gti(v_gti.LOT_ID);
    SELECT QUANTITY_STEP, ACTIVE INTO v_paso, v_activo FROM INV_PRODUCT WHERE ID = v_producto;
    BEGIN
      SELECT WAREHOUSE_ID, ACTIVE INTO v_local, v_ubic_activa FROM INV_LOCATION WHERE ID = p_ubicacion;
    EXCEPTION WHEN NO_DATA_FOUND THEN RAISE_APPLICATION_ERROR(-20052, 'La ubicación de destino no existe.'); END;
    IF v_local <> p_almacen OR v_ubic_activa <> 1 OR v_activo <> 1 OR MOD(p_cantidad,v_paso) <> 0 THEN
      RAISE_APPLICATION_ERROR(-20053, 'Revise la ubicación activa de destino, el producto y el paso de cantidad.');
    END IF;
    INSERT INTO INV_OPERATION (KEY, PAYLOAD_HASH, USER_ID) VALUES (p_clave, p_huella, p_usuario);
    BEGIN
      INSERT INTO INV_VALUATION (PRODUCT_ID,WAREHOUSE_ID,QUANTITY,TOTAL_VALUE) VALUES (v_producto,p_almacen,0,0);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;
    SELECT QUANTITY,TOTAL_VALUE INTO v_total_cant,v_total_valor FROM INV_VALUATION
      WHERE PRODUCT_ID = v_producto AND WAREHOUSE_ID = p_almacen FOR UPDATE WAIT 5;
    BEGIN
      INSERT INTO INV_BALANCE (LOT_ID,LOCATION_ID,QUANTITY,RESERVED) VALUES (v_gti.LOT_ID,p_ubicacion,0,0);
    EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;
    SELECT QUANTITY INTO v_cantidad FROM INV_BALANCE
      WHERE LOT_ID = v_gti.LOT_ID AND LOCATION_ID = p_ubicacion FOR UPDATE WAIT 5;
    -- Se reparte el importe histórico, nunca el costo unitario redondeado.
    IF p_cantidad = v_pendiente THEN
      v_importe := v_valor_pendiente;
      v_estado := CASE WHEN v_gti.LOST_QUANTITY > 0 THEN 'CERRADA_DIFERENCIA' ELSE 'RECIBIDA' END;
    ELSE
      v_importe := ROUND(v_valor_pendiente * p_cantidad / v_pendiente,6);
      v_estado := 'EN_TRANSITO';
    END IF;
    v_total_cant := v_total_cant + p_cantidad;
    v_total_valor := v_total_valor + v_importe;
    UPDATE INV_BALANCE SET QUANTITY = v_cantidad + p_cantidad WHERE LOT_ID = v_gti.LOT_ID AND LOCATION_ID = p_ubicacion;
    UPDATE INV_VALUATION SET QUANTITY = v_total_cant, TOTAL_VALUE = v_total_valor
      WHERE PRODUCT_ID = v_producto AND WAREHOUSE_ID = p_almacen;
    INSERT INTO INV_MOVEMENT (OPERATION_ID,TRANSFER_ID,LOT_ID,LOCATION_ID,USER_ID,KIND,QUANTITY,
      PREVIOUS_QTY,NEXT_QTY,UNIT_COST,TOTAL_COST,WAREHOUSE_QTY,WAREHOUSE_VALUE,DOCUMENT,NOTE,HAPPENED_AT)
      VALUES (p_clave,p_gti,v_gti.LOT_ID,p_ubicacion,p_usuario,'ENTRADA',p_cantidad,v_cantidad,v_cantidad+p_cantidad,
      ROUND(v_importe/p_cantidad,6),v_importe,v_total_cant,v_total_valor,TRIM(p_documento),p_nota,SYS_EXTRACT_UTC(SYSTIMESTAMP))
      RETURNING ID INTO p_movimiento;
    UPDATE INV_TRANSFER SET RECEIVED_QUANTITY = RECEIVED_QUANTITY + p_cantidad,
      RECEIVED_VALUE = RECEIVED_VALUE + v_importe, STATUS = v_estado WHERE ID = p_gti;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_transferencia;
    RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para otra operación.');
  WHEN OTHERS THEN ROLLBACK TO inicio_transferencia; RAISE;
  END;

  PROCEDURE diferencia_transferencia(p_clave VARCHAR2, p_usuario NUMBER, p_almacen NUMBER,
    p_gti NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER, p_documento VARCHAR2, p_motivo VARCHAR2,
    p_resultado OUT NUMBER) IS
    v_gti INV_TRANSFER%ROWTYPE; v_diff INV_TRANSFER_DIFF%ROWTYPE; v_paso NUMBER; v_pendientes NUMBER;
  BEGIN
    SAVEPOINT inicio_transferencia;
    bloquear_gti(p_usuario, p_almacen, p_gti, 'RECIBIR', v_gti);
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 THEN RAISE_APPLICATION_ERROR(-20042, 'La confirmación no es válida.'); END IF;
    BEGIN
      SELECT * INTO v_diff FROM INV_TRANSFER_DIFF WHERE KEY = p_clave;
      IF v_diff.TRANSFER_ID <> p_gti OR v_diff.CREATED_BY_ID <> p_usuario OR v_diff.KIND <> p_tipo
        OR v_diff.QUANTITY <> p_cantidad OR v_diff.DOCUMENT <> TRIM(p_documento) OR v_diff.REASON <> TRIM(p_motivo) THEN
        RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      p_resultado := v_diff.ID; RETURN;
    EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;
    IF v_gti.STATUS NOT IN ('EN_TRANSITO','RECIBIDA','CERRADA_DIFERENCIA')
      OR (v_gti.STATUS IN ('RECIBIDA','CERRADA_DIFERENCIA') AND p_tipo <> 'SOBRANTE') THEN
      RAISE_APPLICATION_ERROR(-20054, 'Solo se documenta una diferencia de una GTI despachada sin acta pendiente.');
    END IF;
    SELECT COUNT(*) INTO v_pendientes FROM INV_TRANSFER_DIFF WHERE TRANSFER_ID = p_gti AND STATUS = 'PENDIENTE';
    IF v_pendientes > 0 THEN
      RAISE_APPLICATION_ERROR(-20057, 'La GTI ya tiene un acta de diferencia pendiente de resolución.');
    END IF;
    SELECT p.QUANTITY_STEP INTO v_paso FROM INV_PRODUCT p JOIN INV_LOT l ON l.PRODUCT_ID = p.ID WHERE l.ID = v_gti.LOT_ID;
    IF p_tipo IS NULL OR p_tipo NOT IN ('FALTANTE','DANADO','SOBRANTE') OR p_cantidad IS NULL OR p_cantidad <= 0
      OR p_cantidad >= 10000000000 OR p_cantidad <> ROUND(p_cantidad,4) OR MOD(p_cantidad,v_paso) <> 0
      OR (p_tipo <> 'SOBRANTE' AND p_cantidad > v_gti.QUANTITY - v_gti.RECEIVED_QUANTITY - v_gti.LOST_QUANTITY) THEN
      RAISE_APPLICATION_ERROR(-20055, 'Revise tipo, cantidad, paso de unidad y pendiente de la diferencia.');
    END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento)) = 0 OR LENGTH(p_documento) > 60
      OR p_motivo IS NULL OR LENGTH(TRIM(p_motivo)) = 0 OR LENGTH(p_motivo) > 240 THEN
      RAISE_APPLICATION_ERROR(-20056, 'El acta y el motivo de la diferencia son obligatorios.');
    END IF;
    INSERT INTO INV_TRANSFER_DIFF (KEY,TRANSFER_ID,KIND,QUANTITY,DOCUMENT,REASON,STATUS,PREVIOUS_STATUS,RESOLVED_VALUE,CREATED_BY_ID,CREATED_AT)
      VALUES (p_clave,p_gti,p_tipo,p_cantidad,TRIM(p_documento),TRIM(p_motivo),'PENDIENTE',v_gti.STATUS,0,p_usuario,SYS_EXTRACT_UTC(SYSTIMESTAMP))
      RETURNING ID INTO p_resultado;
    UPDATE INV_TRANSFER SET STATUS = 'CON_DIFERENCIA' WHERE ID = p_gti;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_transferencia;
    RAISE_APPLICATION_ERROR(-20057, 'La GTI ya tiene un acta de diferencia o la confirmación ya fue usada.');
  WHEN OTHERS THEN ROLLBACK TO inicio_transferencia; RAISE;
  END;


  PROCEDURE crear_transferencia(p_clave VARCHAR2, p_usuario NUMBER, p_origen NUMBER,
    p_destino NUMBER, p_lote NUMBER, p_ubicacion NUMBER, p_cantidad NUMBER,
    p_documento VARCHAR2, p_nota VARCHAR2, p_resultado OUT NUMBER) IS
    v_gti INV_TRANSFER%ROWTYPE; v_activo NUMBER; v_permiso NUMBER; v_local NUMBER;
    v_producto NUMBER; v_paso NUMBER; v_calidad VARCHAR2(16); v_vence DATE;
  BEGIN
    SAVEPOINT inicio_transferencia;
    BEGIN
      SELECT ACTIVE INTO v_activo FROM INV_WAREHOUSE WHERE ID = p_origen FOR UPDATE WAIT 5;
    EXCEPTION WHEN NO_DATA_FOUND THEN RAISE_APPLICATION_ERROR(-20058, 'El almacén de origen no existe.'); END;
    SELECT COUNT(*) INTO v_permiso FROM INV_ASSIGNMENT a JOIN AUTH_USER u ON u.ID = a.USER_ID
      WHERE a.USER_ID = p_usuario AND a.WAREHOUSE_ID = p_origen AND a.ROLE = 'JEFE' AND u.IS_ACTIVE = 1;
    IF v_activo <> 1 OR v_permiso = 0 THEN
      RAISE_APPLICATION_ERROR(-20059, 'Solo jefatura del origen puede crear y autorizar la GTI.');
    END IF;
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 THEN RAISE_APPLICATION_ERROR(-20042, 'La confirmación no es válida.'); END IF;
    BEGIN
      SELECT * INTO v_gti FROM INV_TRANSFER WHERE KEY = p_clave;
      IF v_gti.CREATED_BY_ID <> p_usuario OR v_gti.SOURCE_ID <> p_origen OR v_gti.DESTINATION_ID <> p_destino
        OR v_gti.LOT_ID <> p_lote OR v_gti.LOCATION_ID <> p_ubicacion OR v_gti.QUANTITY <> p_cantidad
        OR v_gti.REQUEST_DOCUMENT <> TRIM(p_documento) OR NVL(v_gti.NOTES,' ') <> NVL(TRIM(p_nota),' ') THEN
        RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      p_resultado := v_gti.ID; RETURN;
    EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;
    SELECT COUNT(*) INTO v_permiso FROM INV_WAREHOUSE WHERE ID = p_destino AND ACTIVE = 1 AND ID <> p_origen;
    IF v_permiso = 0 THEN RAISE_APPLICATION_ERROR(-20060, 'Seleccione un almacén de destino activo y distinto del origen.'); END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento)) = 0 OR LENGTH(p_documento) > 60 OR LENGTH(p_nota) > 240 THEN
      RAISE_APPLICATION_ERROR(-20051, 'Indique un documento de hasta 60 caracteres y una observación de hasta 240.');
    END IF;
    BEGIN
      SELECT l.PRODUCT_ID,l.QUALITY,l.EXPIRES_ON,p.QUANTITY_STEP,p.ACTIVE
        INTO v_producto,v_calidad,v_vence,v_paso,v_activo
        FROM INV_LOT l JOIN INV_PRODUCT p ON p.ID = l.PRODUCT_ID WHERE l.ID = p_lote;
      SELECT WAREHOUSE_ID,ACTIVE INTO v_local,v_permiso FROM INV_LOCATION WHERE ID = p_ubicacion;
    EXCEPTION WHEN NO_DATA_FOUND THEN RAISE_APPLICATION_ERROR(-20061, 'El lote o la ubicación de origen no existen.'); END;
    IF v_local <> p_origen OR v_permiso <> 1 OR v_activo <> 1 THEN
      RAISE_APPLICATION_ERROR(-20062, 'Seleccione un producto y una ubicación activos del origen.');
    END IF;
    IF p_cantidad IS NULL OR p_cantidad <= 0 OR p_cantidad >= 10000000000
      OR p_cantidad <> ROUND(p_cantidad,4) OR MOD(p_cantidad,v_paso) <> 0 THEN
      RAISE_APPLICATION_ERROR(-20063, 'La cantidad debe ser positiva y respetar el paso del producto.');
    END IF;
    IF v_calidad <> 'APTO' OR (v_vence IS NOT NULL AND v_vence <= TRUNC(CAST(SYSTIMESTAMP AT TIME ZONE 'America/La_Paz' AS DATE))) THEN
      RAISE_APPLICATION_ERROR(-20064, 'No se transfiere un lote vencido o bloqueado por calidad.');
    END IF;
    INSERT INTO INV_TRANSFER (KEY,"NUMBER",SOURCE_ID,DESTINATION_ID,LOT_ID,LOCATION_ID,QUANTITY,
      RECEIVED_QUANTITY,LOST_QUANTITY,DISPATCHED_VALUE,RECEIVED_VALUE,LOST_VALUE,STATUS,REQUEST_DOCUMENT,NOTES,CREATED_BY_ID,CREATED_AT)
      VALUES (p_clave,'TMP-'||SUBSTR(p_clave,1,20),p_origen,p_destino,p_lote,p_ubicacion,p_cantidad,
      0,0,0,0,0,'PENDIENTE',TRIM(p_documento),TRIM(p_nota),p_usuario,SYS_EXTRACT_UTC(SYSTIMESTAMP))
      RETURNING ID INTO p_resultado;
    UPDATE INV_TRANSFER SET "NUMBER" = 'GTI-'||LPAD(TO_CHAR(p_resultado),GREATEST(6,LENGTH(TO_CHAR(p_resultado))),'0') WHERE ID = p_resultado;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_transferencia;
    RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para otra transferencia.');
  WHEN OTHERS THEN ROLLBACK TO inicio_transferencia; RAISE;
  END;


  -- Autorización y orden común de bloqueo: OT, entrega, luego valoración/saldo.
  PROCEDURE bloquear_entrega(p_usuario NUMBER, p_almacen NUMBER, p_entrega NUMBER,
    p_rol VARCHAR2, v_entrega OUT INV_MOVEMENT%ROWTYPE, v_ot OUT INV_WORK_ORDER%ROWTYPE) IS
    v_permiso NUMBER; v_orden NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_permiso FROM INV_ASSIGNMENT a
      JOIN AUTH_USER u ON u.ID=a.USER_ID JOIN INV_WAREHOUSE w ON w.ID=a.WAREHOUSE_ID
      WHERE a.USER_ID=p_usuario AND a.WAREHOUSE_ID=p_almacen AND a.ROLE=p_rol
        AND u.IS_ACTIVE=1 AND w.ACTIVE=1;
    IF v_permiso=0 THEN
      RAISE_APPLICATION_ERROR(-20070,'No tiene permiso para esta operación en el almacén activo.');
    END IF;
    BEGIN
      SELECT m.WORK_ORDER_ID INTO v_orden FROM INV_MOVEMENT d
        JOIN INV_RESERVATION r ON r.ID=d.RESERVATION_ID
        JOIN INV_WORK_ORDER_MATERIAL m ON m.ID=r.MATERIAL_ID
        JOIN INV_WORK_ORDER o ON o.ID=m.WORK_ORDER_ID
        JOIN INV_LOCATION l ON l.ID=d.LOCATION_ID
        JOIN INV_LOT t ON t.ID=d.LOT_ID
        WHERE d.ID=p_entrega AND d.KIND='SALIDA' AND o.WAREHOUSE_ID=p_almacen
          AND l.WAREHOUSE_ID=p_almacen AND t.PRODUCT_ID=m.PRODUCT_ID;
      SELECT * INTO v_ot FROM INV_WORK_ORDER WHERE ID=v_orden FOR UPDATE WAIT 5;
      SELECT * INTO v_entrega FROM INV_MOVEMENT WHERE ID=p_entrega FOR UPDATE WAIT 5;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20071,'Seleccione una entrega de OT del almacén activo.');
    END;
  END;

  PROCEDURE registrar_disposicion(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_entrega NUMBER, p_tipo VARCHAR2, p_cantidad NUMBER,
    p_ubicacion NUMBER, p_documento VARCHAR2, p_nota VARCHAR2, p_resultado OUT NUMBER) IS
    v_entrega INV_MOVEMENT%ROWTYPE; v_ot INV_WORK_ORDER%ROWTYPE;
    v_anterior INV_MATERIAL_DISPOSITION%ROWTYPE;
    v_paso NUMBER; v_calidad VARCHAR2(16); v_vence DATE; v_activo NUMBER;
    v_cant_usada NUMBER; v_valor_usado NUMBER; v_importe NUMBER; v_movimiento NUMBER;
    v_permiso NUMBER;
  BEGIN
    SAVEPOINT inicio_disposicion;
    IF p_tipo IS NULL OR p_tipo NOT IN ('DEVOLUCION','MERMA') THEN
      RAISE_APPLICATION_ERROR(-20072,'Seleccione devolución útil o merma.');
    END IF;
    bloquear_entrega(p_usuario,p_almacen,p_entrega,
      CASE WHEN p_tipo='DEVOLUCION' THEN 'BODEGUERO' ELSE 'SUPERVISOR' END,v_entrega,v_ot);
    IF p_clave IS NULL OR LENGTH(p_clave)<>36 OR p_huella IS NULL OR LENGTH(p_huella)<>64 THEN
      RAISE_APPLICATION_ERROR(-20073,'La confirmación no es válida.');
    END IF;
    BEGIN
      SELECT * INTO v_anterior FROM INV_MATERIAL_DISPOSITION WHERE KEY=p_clave;
      IF v_anterior.PAYLOAD_HASH<>p_huella OR v_anterior.CREATED_BY_ID<>p_usuario
        OR v_anterior.DELIVERY_ID<>p_entrega THEN
        RAISE_APPLICATION_ERROR(-20074,'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      p_resultado:=v_anterior.ID; RETURN;
    EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;
    IF v_ot.STATUS<>'EN_EJECUCION' OR v_ot.AUTHORIZED_BY_ID IS NULL THEN
      RAISE_APPLICATION_ERROR(-20075,'La OT debe estar autorizada y en ejecución; no cerrada ni cancelada.');
    END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento))=0 OR LENGTH(p_documento)>60
      OR p_nota IS NULL OR LENGTH(TRIM(p_nota))=0 OR LENGTH(p_nota)>240 THEN
      RAISE_APPLICATION_ERROR(-20076,'Indique documento e inspección o justificación de hasta 240 caracteres.');
    END IF;
    SELECT p.QUANTITY_STEP,l.QUALITY,l.EXPIRES_ON,p.ACTIVE
      INTO v_paso,v_calidad,v_vence,v_activo
      FROM INV_LOT l JOIN INV_PRODUCT p ON p.ID=l.PRODUCT_ID WHERE l.ID=v_entrega.LOT_ID;
    IF p_cantidad IS NULL OR p_cantidad<=0 OR p_cantidad>=10000000000
      OR p_cantidad<>ROUND(p_cantidad,4) OR MOD(p_cantidad,v_paso)<>0 THEN
      RAISE_APPLICATION_ERROR(-20077,'La cantidad debe ser positiva y respetar el paso del producto.');
    END IF;
    IF p_tipo='DEVOLUCION' THEN
      SELECT COUNT(*) INTO v_permiso FROM INV_LOCATION
        WHERE ID=p_ubicacion AND WAREHOUSE_ID=p_almacen AND ACTIVE=1;
      IF v_permiso=0 OR v_activo<>1 THEN
        RAISE_APPLICATION_ERROR(-20078,'Seleccione producto y ubicación activos del mismo almacén.');
      END IF;
      IF v_calidad<>'APTO' OR (v_vence IS NOT NULL AND
        v_vence<=TRUNC(CAST(SYSTIMESTAMP AT TIME ZONE 'America/La_Paz' AS DATE))) THEN
        RAISE_APPLICATION_ERROR(-20079,'No se devuelve como útil un lote vencido o bloqueado por calidad.');
      END IF;
    ELSIF p_ubicacion IS NOT NULL THEN
      RAISE_APPLICATION_ERROR(-20080,'La merma no tiene ubicación de reingreso.');
    END IF;
    SELECT NVL(SUM(QUANTITY),0),NVL(SUM(TOTAL_COST),0) INTO v_cant_usada,v_valor_usado
      FROM INV_MATERIAL_DISPOSITION WHERE DELIVERY_ID=p_entrega AND STATUS<>'RECHAZADA';
    IF p_cantidad>v_entrega.QUANTITY-v_cant_usada THEN
      RAISE_APPLICATION_ERROR(-20081,'La cantidad supera el saldo justificable de esta entrega.');
    END IF;
    -- La última asignación toma el remanente; el importe no depende del CPP actual.
    IF p_cantidad=v_entrega.QUANTITY-v_cant_usada THEN
      v_importe:=v_entrega.TOTAL_COST-v_valor_usado;
    ELSE
      v_importe:=LEAST(v_entrega.TOTAL_COST-v_valor_usado,
        ROUND(p_cantidad*v_entrega.TOTAL_COST/v_entrega.QUANTITY,6));
    END IF;
    INSERT INTO INV_MATERIAL_DISPOSITION (KEY,PAYLOAD_HASH,DELIVERY_ID,KIND,STATUS,
      QUANTITY,TOTAL_COST,LOCATION_ID,DOCUMENT,NOTE,CREATED_BY_ID,CREATED_AT)
      VALUES (p_clave,p_huella,p_entrega,p_tipo,
        CASE WHEN p_tipo='DEVOLUCION' THEN 'CONFIRMADA' ELSE 'PENDIENTE' END,
        p_cantidad,v_importe,p_ubicacion,TRIM(p_documento),TRIM(p_nota),p_usuario,
        SYS_EXTRACT_UTC(SYSTIMESTAMP)) RETURNING ID INTO p_resultado;
    IF p_tipo='DEVOLUCION' THEN
      -- Una clave de movimiento previo no puede reaprovecharse como devolución.
      SELECT COUNT(*) INTO v_permiso FROM INV_OPERATION WHERE KEY=p_clave;
      IF v_permiso>0 THEN
        RAISE_APPLICATION_ERROR(-20074,'Esta confirmación ya fue usada para otra operación.');
      END IF;
      registrar_movimiento_valorado(p_clave,p_huella,p_usuario,p_almacen,v_entrega.LOT_ID,
        p_ubicacion,'ENTRADA',p_cantidad,ROUND(v_importe/p_cantidad,6),
        p_documento,p_nota,v_movimiento,v_importe);
      UPDATE INV_MATERIAL_DISPOSITION SET MOVEMENT_ID=v_movimiento WHERE ID=p_resultado;
    END IF;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_disposicion;
    RAISE_APPLICATION_ERROR(-20074,'Esta confirmación ya fue usada para datos diferentes.');
  WHEN OTHERS THEN ROLLBACK TO inicio_disposicion; RAISE;
  END;

  PROCEDURE resolver_merma(p_usuario NUMBER, p_almacen NUMBER, p_disposicion NUMBER,
    p_decision VARCHAR2, p_motivo VARCHAR2, p_resultado OUT NUMBER) IS
    v_acta INV_MATERIAL_DISPOSITION%ROWTYPE;
    v_entrega INV_MOVEMENT%ROWTYPE; v_ot INV_WORK_ORDER%ROWTYPE; v_entrega_id NUMBER;
  BEGIN
    SAVEPOINT inicio_revision_merma;
    BEGIN
      SELECT DELIVERY_ID INTO v_entrega_id FROM INV_MATERIAL_DISPOSITION
        WHERE ID=p_disposicion AND KIND='MERMA';
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20082,'El acta de merma no existe.');
    END;
    bloquear_entrega(p_usuario,p_almacen,v_entrega_id,'JEFE',v_entrega,v_ot);
    SELECT * INTO v_acta FROM INV_MATERIAL_DISPOSITION WHERE ID=p_disposicion FOR UPDATE WAIT 5;
    IF p_decision IS NULL OR p_decision NOT IN ('APROBADA','RECHAZADA')
      OR LENGTH(p_motivo)>240 OR (p_decision='RECHAZADA' AND TRIM(p_motivo) IS NULL) THEN
      RAISE_APPLICATION_ERROR(-20083,'Seleccione aprobar o rechazar; el rechazo necesita motivo.');
    END IF;
    IF v_acta.STATUS<>'PENDIENTE' THEN
      IF v_acta.STATUS=p_decision AND v_acta.REVIEWED_BY_ID=p_usuario
        AND NVL(v_acta.REVIEW_REASON,' ')=NVL(TRIM(p_motivo),' ') THEN
        p_resultado:=v_acta.ID; RETURN;
      END IF;
      RAISE_APPLICATION_ERROR(-20084,'Esta merma ya fue resuelta con otra confirmación.');
    END IF;
    IF v_ot.STATUS<>'EN_EJECUCION' OR v_ot.AUTHORIZED_BY_ID IS NULL THEN
      RAISE_APPLICATION_ERROR(-20075,'La OT debe estar autorizada y en ejecución; no cerrada ni cancelada.');
    END IF;
    UPDATE INV_MATERIAL_DISPOSITION SET STATUS=p_decision,REVIEWED_BY_ID=p_usuario,
      REVIEW_REASON=TRIM(p_motivo),REVIEWED_AT=SYS_EXTRACT_UTC(SYSTIMESTAMP)
      WHERE ID=p_disposicion;
    p_resultado:=p_disposicion;
  EXCEPTION WHEN OTHERS THEN ROLLBACK TO inicio_revision_merma; RAISE;
  END;


  PROCEDURE bloquear_ot_cierre(p_usuario NUMBER, p_almacen NUMBER, p_ot NUMBER,
    p_rol VARCHAR2, v_ot OUT INV_WORK_ORDER%ROWTYPE) IS
    v_permiso NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v_permiso FROM INV_ASSIGNMENT a JOIN AUTH_USER u ON u.ID=a.USER_ID
      JOIN INV_WAREHOUSE w ON w.ID=a.WAREHOUSE_ID
      WHERE a.USER_ID=p_usuario AND a.WAREHOUSE_ID=p_almacen AND a.ROLE=p_rol
        AND u.IS_ACTIVE=1 AND w.ACTIVE=1;
    IF v_permiso=0 THEN
      RAISE_APPLICATION_ERROR(-20100,'No tiene permiso para esta operación de cierre en el almacén activo.');
    END IF;
    BEGIN
      SELECT * INTO v_ot FROM INV_WORK_ORDER WHERE ID=p_ot AND WAREHOUSE_ID=p_almacen FOR UPDATE WAIT 5;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20101,'La OT no pertenece al almacén activo.');
    END;
  END;

  PROCEDURE declarar_produccion(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_ot NUMBER, p_cantidad NUMBER, p_documento VARCHAR2,
    p_motivo VARCHAR2, p_consumo_confirmado NUMBER, p_resultado OUT NUMBER) IS
    v_ot INV_WORK_ORDER%ROWTYPE; v_declaracion INV_PROD_COMPLETION%ROWTYPE;
    v_paso NUMBER; v_activo NUMBER; v_fabricable NUMBER; v_cuenta NUMBER; v_diferencias NUMBER;
    v_entregado NUMBER; v_devuelto NUMBER; v_merma NUMBER; v_consumido NUMBER;
  BEGIN
    SAVEPOINT inicio_declarar;
    bloquear_ot_cierre(p_usuario,p_almacen,p_ot,'SUPERVISOR',v_ot);
    IF p_clave IS NULL OR LENGTH(p_clave)<>36 OR p_huella IS NULL OR LENGTH(p_huella)<>64 THEN
      RAISE_APPLICATION_ERROR(-20102,'La confirmación de producción no es válida.');
    END IF;
    BEGIN
      SELECT * INTO v_declaracion FROM INV_PROD_COMPLETION WHERE KEY=p_clave;
      IF v_declaracion.PAYLOAD_HASH<>p_huella OR v_declaracion.CREATED_BY_ID<>p_usuario
        OR v_declaracion.WORK_ORDER_ID<>p_ot THEN
        RAISE_APPLICATION_ERROR(-20108,'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      p_resultado:=v_declaracion.ID; RETURN;
    EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;
    IF v_ot.STATUS<>'EN_EJECUCION' OR v_ot.AUTHORIZED_BY_ID IS NULL THEN
      RAISE_APPLICATION_ERROR(-20103,'La OT debe estar autorizada y en ejecución para declarar el cierre.');
    END IF;
    SELECT QUANTITY_STEP,ACTIVE,MANUFACTURABLE INTO v_paso,v_activo,v_fabricable
      FROM INV_PRODUCT WHERE ID=v_ot.PRODUCT_ID;
    IF v_activo<>1 OR v_fabricable<>1 THEN
      RAISE_APPLICATION_ERROR(-20113,'El producto debe estar activo y marcado como fabricable.');
    END IF;
    IF p_cantidad IS NULL OR p_cantidad<=0 OR p_cantidad>v_ot.QUANTITY
      OR p_cantidad<>ROUND(p_cantidad,4) OR MOD(p_cantidad,v_paso)<>0 THEN
      RAISE_APPLICATION_ERROR(-20103,'La producción debe ser positiva, respetar el paso y no superar lo planificado.');
    END IF;
    IF NVL(p_consumo_confirmado,0)<>1 OR TRIM(p_documento) IS NULL
      OR LENGTH(p_documento)>60 OR LENGTH(p_motivo)>240 THEN
      RAISE_APPLICATION_ERROR(-20104,'Confirme explícitamente el consumo e indique un documento válido.');
    END IF;
    SELECT COUNT(*) INTO v_cuenta FROM INV_MATERIAL_DISPOSITION a
      JOIN INV_MOVEMENT d ON d.ID=a.DELIVERY_ID JOIN INV_RESERVATION r ON r.ID=d.RESERVATION_ID
      JOIN INV_WORK_ORDER_MATERIAL m ON m.ID=r.MATERIAL_ID
      WHERE m.WORK_ORDER_ID=p_ot AND a.STATUS='PENDIENTE';
    IF v_cuenta>0 THEN
      RAISE_APPLICATION_ERROR(-20105,'Resuelva las actas de merma pendientes antes de declarar el cierre.');
    END IF;
    INSERT INTO INV_PROD_COMPLETION (KEY,PAYLOAD_HASH,WORK_ORDER_ID,QUANTITY,STATUS,
      DOCUMENT,REASON,DELIVERED_VALUE,RETURNED_VALUE,SCRAP_VALUE,CONSUMED_VALUE,CREATED_BY_ID,CREATED_AT)
      VALUES (p_clave,p_huella,p_ot,p_cantidad,'PENDIENTE',TRIM(p_documento),TRIM(p_motivo),
        0,0,0,0,p_usuario,SYS_EXTRACT_UTC(SYSTIMESTAMP)) RETURNING ID INTO p_resultado;
    INSERT INTO INV_PROD_CONSUMPTION (COMPLETION_ID,DELIVERY_ID,RETURNED_QUANTITY,SCRAP_QUANTITY,
      CONSUMED_QUANTITY,RETURNED_VALUE,SCRAP_VALUE,CONSUMED_VALUE)
      SELECT p_resultado,d.ID,NVL(a.RQ,0),NVL(a.SQ,0),d.QUANTITY-NVL(a.RQ,0)-NVL(a.SQ,0),
        NVL(a.RV,0),NVL(a.SV,0),d.TOTAL_COST-NVL(a.RV,0)-NVL(a.SV,0)
      FROM INV_MOVEMENT d JOIN INV_RESERVATION r ON r.ID=d.RESERVATION_ID
        JOIN INV_WORK_ORDER_MATERIAL m ON m.ID=r.MATERIAL_ID
        LEFT JOIN (SELECT DELIVERY_ID,
          SUM(CASE WHEN KIND='DEVOLUCION' AND STATUS='CONFIRMADA' THEN QUANTITY ELSE 0 END) RQ,
          SUM(CASE WHEN KIND='MERMA' AND STATUS='APROBADA' THEN QUANTITY ELSE 0 END) SQ,
          SUM(CASE WHEN KIND='DEVOLUCION' AND STATUS='CONFIRMADA' THEN TOTAL_COST ELSE 0 END) RV,
          SUM(CASE WHEN KIND='MERMA' AND STATUS='APROBADA' THEN TOTAL_COST ELSE 0 END) SV
          FROM INV_MATERIAL_DISPOSITION GROUP BY DELIVERY_ID) a ON a.DELIVERY_ID=d.ID
      WHERE m.WORK_ORDER_ID=p_ot AND d.KIND='SALIDA';
    SELECT COUNT(*) INTO v_cuenta FROM INV_PROD_CONSUMPTION
      WHERE COMPLETION_ID=p_resultado AND CONSUMED_QUANTITY>0;
    IF v_cuenta=0 THEN
      RAISE_APPLICATION_ERROR(-20106,'Debe declarar consumo real de material para ingresar producto fabricado.');
    END IF;
    SELECT NVL(SUM(d.TOTAL_COST),0),NVL(SUM(c.RETURNED_VALUE),0),
      NVL(SUM(c.SCRAP_VALUE),0),NVL(SUM(c.CONSUMED_VALUE),0)
      INTO v_entregado,v_devuelto,v_merma,v_consumido
      FROM INV_PROD_CONSUMPTION c JOIN INV_MOVEMENT d ON d.ID=c.DELIVERY_ID
      WHERE c.COMPLETION_ID=p_resultado;
    SELECT COUNT(*) INTO v_diferencias FROM INV_WORK_ORDER_MATERIAL m
      WHERE m.WORK_ORDER_ID=p_ot AND (m.DELIVERED_QUANTITY<m.REQUIRED_QUANTITY OR
        NVL((SELECT SUM(c.CONSUMED_QUANTITY) FROM INV_PROD_CONSUMPTION c
          JOIN INV_MOVEMENT d ON d.ID=c.DELIVERY_ID JOIN INV_RESERVATION r ON r.ID=d.RESERVATION_ID
          WHERE c.COMPLETION_ID=p_resultado AND r.MATERIAL_ID=m.ID),0)
          <>ROUND(m.REQUIRED_QUANTITY*p_cantidad/v_ot.QUANTITY,4));
    IF (p_cantidad<>v_ot.QUANTITY OR v_diferencias>0) AND TRIM(p_motivo) IS NULL THEN
      RAISE_APPLICATION_ERROR(-20107,'Justifique la producción menor o las diferencias de materiales respecto del plan.');
    END IF;
    UPDATE INV_PROD_COMPLETION SET DELIVERED_VALUE=v_entregado,RETURNED_VALUE=v_devuelto,
      SCRAP_VALUE=v_merma,CONSUMED_VALUE=v_consumido WHERE ID=p_resultado;
    UPDATE INV_WORK_ORDER SET STATUS='PENDIENTE_CIERRE' WHERE ID=p_ot;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_declarar;
    RAISE_APPLICATION_ERROR(-20108,'Esta confirmación ya fue usada para otra declaración.');
  WHEN OTHERS THEN ROLLBACK TO inicio_declarar; RAISE;
  END;

  PROCEDURE devolver_produccion(p_usuario NUMBER, p_almacen NUMBER, p_declaracion NUMBER,
    p_motivo VARCHAR2, p_resultado OUT NUMBER) IS
    v_id NUMBER; v_ot INV_WORK_ORDER%ROWTYPE; v_declaracion INV_PROD_COMPLETION%ROWTYPE;
  BEGIN
    SAVEPOINT inicio_devolver_produccion;
    BEGIN
      SELECT WORK_ORDER_ID INTO v_id FROM INV_PROD_COMPLETION WHERE ID=p_declaracion;
    EXCEPTION WHEN NO_DATA_FOUND THEN RAISE_APPLICATION_ERROR(-20112,'La declaración no existe.'); END;
    bloquear_ot_cierre(p_usuario,p_almacen,v_id,'BODEGUERO',v_ot);
    SELECT * INTO v_declaracion FROM INV_PROD_COMPLETION WHERE ID=p_declaracion FOR UPDATE WAIT 5;
    IF TRIM(p_motivo) IS NULL OR LENGTH(p_motivo)>240 THEN
      RAISE_APPLICATION_ERROR(-20104,'Indique el motivo de devolución de hasta 240 caracteres.');
    END IF;
    IF v_declaracion.STATUS='DEVUELTA' AND v_declaracion.REVIEWED_BY_ID=p_usuario
      AND v_declaracion.REVIEW_REASON=TRIM(p_motivo) THEN p_resultado:=p_declaracion; RETURN; END IF;
    IF v_declaracion.STATUS<>'PENDIENTE' OR v_ot.STATUS<>'PENDIENTE_CIERRE' THEN
      RAISE_APPLICATION_ERROR(-20109,'Esta declaración ya no está pendiente para devolver.');
    END IF;
    UPDATE INV_PROD_COMPLETION SET STATUS='DEVUELTA',REVIEWED_BY_ID=p_usuario,
      REVIEWED_AT=SYS_EXTRACT_UTC(SYSTIMESTAMP),REVIEW_REASON=TRIM(p_motivo) WHERE ID=p_declaracion;
    UPDATE INV_WORK_ORDER SET STATUS='EN_EJECUCION' WHERE ID=v_id;
    p_resultado:=p_declaracion;
  EXCEPTION WHEN OTHERS THEN ROLLBACK TO inicio_devolver_produccion; RAISE;
  END;

  PROCEDURE recibir_produccion(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_declaracion NUMBER, p_lote_codigo VARCHAR2, p_ubicacion NUMBER,
    p_vence DATE, p_documento VARCHAR2, p_inspeccion VARCHAR2, p_apto NUMBER,
    p_resultado OUT NUMBER) IS
    v_id NUMBER; v_ot INV_WORK_ORDER%ROWTYPE; v_declaracion INV_PROD_COMPLETION%ROWTYPE;
    v_permiso NUMBER; v_activo NUMBER; v_fabricable NUMBER; v_perecedero NUMBER;
    v_lote NUMBER; v_movimiento NUMBER; v_reservado NUMBER; v_dummy NUMBER;
  BEGIN
    SAVEPOINT inicio_recibir_produccion;
    BEGIN
      SELECT WORK_ORDER_ID INTO v_id FROM INV_PROD_COMPLETION WHERE ID=p_declaracion;
    EXCEPTION WHEN NO_DATA_FOUND THEN RAISE_APPLICATION_ERROR(-20112,'La declaración no existe.'); END;
    bloquear_ot_cierre(p_usuario,p_almacen,v_id,'BODEGUERO',v_ot);
    SELECT * INTO v_declaracion FROM INV_PROD_COMPLETION WHERE ID=p_declaracion FOR UPDATE WAIT 5;
    IF p_clave IS NULL OR LENGTH(p_clave)<>36 OR p_huella IS NULL OR LENGTH(p_huella)<>64 THEN
      RAISE_APPLICATION_ERROR(-20102,'La confirmación de recepción no es válida.');
    END IF;
    IF v_declaracion.STATUS='RECIBIDA' THEN
      IF v_declaracion.RECEIVE_KEY=p_clave AND v_declaracion.RECEIVE_HASH=p_huella
        AND v_declaracion.REVIEWED_BY_ID=p_usuario THEN p_resultado:=p_declaracion; RETURN; END IF;
      RAISE_APPLICATION_ERROR(-20108,'Esta recepción ya fue confirmada con datos diferentes.');
    END IF;
    IF v_declaracion.STATUS<>'PENDIENTE' OR v_ot.STATUS<>'PENDIENTE_CIERRE' THEN
      RAISE_APPLICATION_ERROR(-20109,'La declaración ya no está pendiente de recepción.');
    END IF;
    IF NVL(p_apto,0)<>1 OR TRIM(p_inspeccion) IS NULL OR LENGTH(p_inspeccion)>240
      OR TRIM(p_documento) IS NULL OR LENGTH(p_documento)>60
      OR TRIM(p_lote_codigo) IS NULL OR LENGTH(p_lote_codigo)>40 THEN
      RAISE_APPLICATION_ERROR(-20110,'Confirme inspección apta, lote nuevo, documento y resultado de inspección.');
    END IF;
    SELECT ACTIVE,MANUFACTURABLE,PERISHABLE INTO v_activo,v_fabricable,v_perecedero
      FROM INV_PRODUCT WHERE ID=v_ot.PRODUCT_ID;
    IF v_activo<>1 OR v_fabricable<>1 THEN
      RAISE_APPLICATION_ERROR(-20113,'El producto debe estar activo y marcado como fabricable.');
    END IF;
    IF (v_perecedero=1 AND p_vence IS NULL) OR (p_vence IS NOT NULL
      AND p_vence<=TRUNC(CAST(SYSTIMESTAMP AT TIME ZONE 'America/La_Paz' AS DATE))) THEN
      RAISE_APPLICATION_ERROR(-20110,'Indique un vencimiento futuro para el lote cuando corresponda.');
    END IF;
    SELECT COUNT(*) INTO v_permiso FROM INV_LOCATION WHERE ID=p_ubicacion
      AND WAREHOUSE_ID=p_almacen AND ACTIVE=1;
    IF v_permiso=0 THEN
      RAISE_APPLICATION_ERROR(-20110,'Seleccione una ubicación activa del mismo almacén.');
    END IF;
    SELECT COUNT(*) INTO v_permiso FROM INV_OPERATION WHERE KEY=p_clave;
    IF v_permiso>0 THEN
      RAISE_APPLICATION_ERROR(-20108,'Esta confirmación ya fue usada para otra operación.');
    END IF;
    -- Prebloquear todas las valoraciones en orden SKU, incluyendo el terminado.
    -- Evita ciclos entre dos cierres que liberen materiales diferentes.
    FOR item IN (SELECT PRODUCT_ID FROM INV_WORK_ORDER_MATERIAL WHERE WORK_ORDER_ID=v_id
      UNION SELECT PRODUCT_ID FROM INV_WORK_ORDER WHERE ID=v_id ORDER BY PRODUCT_ID) LOOP
      BEGIN
        INSERT INTO INV_VALUATION (PRODUCT_ID,WAREHOUSE_ID,QUANTITY,TOTAL_VALUE)
          VALUES (item.PRODUCT_ID,p_almacen,0,0);
      EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;
      SELECT QUANTITY INTO v_dummy FROM INV_VALUATION
        WHERE PRODUCT_ID=item.PRODUCT_ID AND WAREHOUSE_ID=p_almacen FOR UPDATE WAIT 5;
    END LOOP;
    FOR item IN (SELECT r.ID,r.LOT_ID,r.LOCATION_ID,r.MATERIAL_ID,m.PRODUCT_ID,
        r.QUANTITY-r.DELIVERED_QUANTITY-r.RELEASED_QUANTITY REMAINING
      FROM INV_RESERVATION r JOIN INV_WORK_ORDER_MATERIAL m ON m.ID=r.MATERIAL_ID
      WHERE m.WORK_ORDER_ID=v_id ORDER BY m.PRODUCT_ID,r.LOT_ID,r.LOCATION_ID,r.ID) LOOP
      IF item.REMAINING>0 THEN
        ajustar_reservado(p_usuario,p_almacen,item.PRODUCT_ID,item.LOT_ID,item.LOCATION_ID,
          -item.REMAINING,v_reservado);
        UPDATE INV_RESERVATION SET RELEASED_QUANTITY=RELEASED_QUANTITY+item.REMAINING WHERE ID=item.ID;
        UPDATE INV_WORK_ORDER_MATERIAL SET RESERVED_QUANTITY=RESERVED_QUANTITY-item.REMAINING
          WHERE ID=item.MATERIAL_ID;
      END IF;
    END LOOP;
    INSERT INTO INV_LOT (PRODUCT_ID,CODE,EXPIRES_ON,QUALITY)
      VALUES (v_ot.PRODUCT_ID,TRIM(p_lote_codigo),p_vence,'APTO') RETURNING ID INTO v_lote;
    registrar_movimiento_valorado(p_clave,p_huella,p_usuario,p_almacen,v_lote,p_ubicacion,
      'ENTRADA',v_declaracion.QUANTITY,ROUND(v_declaracion.CONSUMED_VALUE/v_declaracion.QUANTITY,6),
      p_documento,p_inspeccion,v_movimiento,v_declaracion.CONSUMED_VALUE);
    UPDATE INV_PROD_COMPLETION SET STATUS='RECIBIDA',RECEIVE_KEY=p_clave,RECEIVE_HASH=p_huella,
      MOVEMENT_ID=v_movimiento,REVIEWED_BY_ID=p_usuario,REVIEWED_AT=SYS_EXTRACT_UTC(SYSTIMESTAMP),
      REVIEW_REASON=TRIM(p_inspeccion) WHERE ID=p_declaracion;
    UPDATE INV_WORK_ORDER SET STATUS='CERRADA' WHERE ID=v_id;
    p_resultado:=p_declaracion;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_recibir_produccion;
    RAISE_APPLICATION_ERROR(-20111,'El lote ya existe o esta confirmación pertenece a otra recepción.');
  WHEN OTHERS THEN ROLLBACK TO inicio_recibir_produccion; RAISE;
  END;

  PROCEDURE resolver_diferencia_transferencia(p_clave VARCHAR2, p_huella VARCHAR2,
    p_usuario NUMBER, p_almacen NUMBER, p_discrepancia NUMBER, p_decision VARCHAR2,
    p_ubicacion NUMBER, p_documento VARCHAR2, p_motivo VARCHAR2, p_resultado OUT NUMBER) IS
    v_transfer_id NUMBER; v_gti INV_TRANSFER%ROWTYPE; v_diff INV_TRANSFER_DIFF%ROWTYPE;
    v_prev INV_TRANSFER_DIFF%ROWTYPE; v_pendiente NUMBER; v_valor_pendiente NUMBER;
    v_importe NUMBER; v_estado VARCHAR2(20); v_producto NUMBER; v_paso NUMBER;
    v_activo NUMBER; v_local NUMBER; v_ubic_activa NUMBER;
    v_total_cant NUMBER; v_total_valor NUMBER; v_cantidad NUMBER; v_movimiento NUMBER;
    v_op_count NUMBER;
  BEGIN
    SAVEPOINT inicio_resolver_diff;
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 OR p_huella IS NULL OR LENGTH(p_huella) <> 64 THEN
      RAISE_APPLICATION_ERROR(-20042, 'La confirmación no es válida.');
    END IF;
    BEGIN
      SELECT TRANSFER_ID INTO v_transfer_id FROM INV_TRANSFER_DIFF WHERE ID = p_discrepancia;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20120, 'El acta de diferencia no existe.');
    END;
    bloquear_gti(p_usuario, p_almacen, v_transfer_id, 'RESOLVER', v_gti);
    SELECT * INTO v_diff FROM INV_TRANSFER_DIFF WHERE ID = p_discrepancia FOR UPDATE WAIT 5;
    BEGIN
      SELECT * INTO v_prev FROM INV_TRANSFER_DIFF WHERE RESOLVE_KEY = p_clave;
      IF v_prev.ID <> p_discrepancia OR v_prev.RESOLVED_BY_ID <> p_usuario OR v_prev.RESOLVE_HASH <> p_huella THEN
        RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      p_resultado := v_prev.ID; RETURN;
    EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;
    IF v_gti.STATUS <> 'CON_DIFERENCIA' OR v_diff.STATUS <> 'PENDIENTE' THEN
      RAISE_APPLICATION_ERROR(-20121, 'Solo se resuelve un acta de diferencia pendiente.');
    END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento)) = 0 OR LENGTH(p_documento) > 60
      OR p_motivo IS NULL OR LENGTH(TRIM(p_motivo)) = 0 OR LENGTH(p_motivo) > 240 THEN
      RAISE_APPLICATION_ERROR(-20122, 'Indique documento de resolución (hasta 60 caracteres) y motivo (hasta 240).');
    END IF;
    IF p_decision = 'RECHAZADA' THEN
      IF p_ubicacion IS NOT NULL THEN
        RAISE_APPLICATION_ERROR(-20123, 'Rechazar el acta no admite ubicación de destino.');
      END IF;
      UPDATE INV_TRANSFER_DIFF
        SET STATUS = 'RECHAZADA', RESOLUTION = 'RECHAZADA', RESOLVED_VALUE = 0,
            RESOLVE_KEY = p_clave, RESOLVE_HASH = p_huella,
            RESOLUTION_DOCUMENT = TRIM(p_documento), RESOLUTION_REASON = TRIM(p_motivo),
            RESOLVED_BY_ID = p_usuario, RESOLVED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP)
        WHERE ID = p_discrepancia;
      UPDATE INV_TRANSFER SET STATUS = v_diff.PREVIOUS_STATUS WHERE ID = v_gti.ID;
    ELSIF p_decision = 'PERDIDA_TRANSITO' THEN
      IF v_diff.KIND NOT IN ('FALTANTE', 'DANADO') OR p_ubicacion IS NOT NULL THEN
        RAISE_APPLICATION_ERROR(-20123, 'La pérdida en tránsito solo aplica a actas de faltante o daño, sin ubicación.');
      END IF;
      v_pendiente := v_gti.QUANTITY - v_gti.RECEIVED_QUANTITY - v_gti.LOST_QUANTITY;
      v_valor_pendiente := v_gti.DISPATCHED_VALUE - v_gti.RECEIVED_VALUE - v_gti.LOST_VALUE;
      IF v_diff.QUANTITY > v_pendiente THEN
        RAISE_APPLICATION_ERROR(-20124, 'La cantidad del acta supera el saldo pendiente en tránsito.');
      END IF;
      IF v_diff.QUANTITY = v_pendiente THEN
        v_importe := v_valor_pendiente;
        v_estado := 'CERRADA_DIFERENCIA';
      ELSE
        v_importe := ROUND(v_valor_pendiente * v_diff.QUANTITY / v_pendiente, 6);
        v_estado := 'EN_TRANSITO';
      END IF;
      UPDATE INV_TRANSFER
        SET LOST_QUANTITY = LOST_QUANTITY + v_diff.QUANTITY,
            LOST_VALUE = LOST_VALUE + v_importe,
            STATUS = v_estado
        WHERE ID = v_gti.ID;
      UPDATE INV_TRANSFER_DIFF
        SET STATUS = 'APROBADA', RESOLUTION = 'PERDIDA_TRANSITO', RESOLVED_VALUE = v_importe,
            RESOLVE_KEY = p_clave, RESOLVE_HASH = p_huella,
            RESOLUTION_DOCUMENT = TRIM(p_documento), RESOLUTION_REASON = TRIM(p_motivo),
            RESOLVED_BY_ID = p_usuario, RESOLVED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP)
        WHERE ID = p_discrepancia;
    ELSIF p_decision = 'CIERRE_ADMIN' THEN
      IF v_diff.KIND <> 'SOBRANTE' OR p_ubicacion IS NOT NULL THEN
        RAISE_APPLICATION_ERROR(-20123, 'El cierre administrativo sin ingreso solo aplica a actas de sobrante.');
      END IF;
      UPDATE INV_TRANSFER_DIFF
        SET STATUS = 'APROBADA', RESOLUTION = 'CIERRE_ADMIN', RESOLVED_VALUE = 0,
            RESOLVE_KEY = p_clave, RESOLVE_HASH = p_huella,
            RESOLUTION_DOCUMENT = TRIM(p_documento), RESOLUTION_REASON = TRIM(p_motivo),
            RESOLVED_BY_ID = p_usuario, RESOLVED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP)
        WHERE ID = p_discrepancia;
      UPDATE INV_TRANSFER SET STATUS = v_diff.PREVIOUS_STATUS WHERE ID = v_gti.ID;
    ELSIF p_decision = 'INGRESO_SOBRANTE' THEN
      IF v_diff.KIND <> 'SOBRANTE' OR p_ubicacion IS NULL THEN
        RAISE_APPLICATION_ERROR(-20123, 'El ingreso de sobrante requiere un acta de sobrante y una ubicación activa de destino.');
      END IF;
      SELECT COUNT(*) INTO v_op_count FROM INV_OPERATION WHERE KEY = p_clave;
      IF v_op_count > 0 THEN
        RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para otra operación.');
      END IF;
      v_producto := producto_gti(v_gti.LOT_ID);
      SELECT QUANTITY_STEP, ACTIVE INTO v_paso, v_activo FROM INV_PRODUCT WHERE ID = v_producto;
      BEGIN
        SELECT WAREHOUSE_ID, ACTIVE INTO v_local, v_ubic_activa FROM INV_LOCATION WHERE ID = p_ubicacion;
      EXCEPTION WHEN NO_DATA_FOUND THEN
        RAISE_APPLICATION_ERROR(-20052, 'La ubicación de destino no existe.');
      END;
      IF v_local <> p_almacen OR v_ubic_activa <> 1 OR v_activo <> 1 OR MOD(v_diff.QUANTITY, v_paso) <> 0 THEN
        RAISE_APPLICATION_ERROR(-20053, 'Revise la ubicación activa de destino, el producto y el paso de cantidad.');
      END IF;
      v_importe := ROUND(v_gti.DISPATCHED_VALUE * v_diff.QUANTITY / v_gti.QUANTITY, 6);
      INSERT INTO INV_OPERATION (KEY, PAYLOAD_HASH, USER_ID) VALUES (p_clave, p_huella, p_usuario);
      BEGIN
        INSERT INTO INV_VALUATION (PRODUCT_ID,WAREHOUSE_ID,QUANTITY,TOTAL_VALUE) VALUES (v_producto,p_almacen,0,0);
      EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;
      SELECT QUANTITY,TOTAL_VALUE INTO v_total_cant,v_total_valor FROM INV_VALUATION
        WHERE PRODUCT_ID = v_producto AND WAREHOUSE_ID = p_almacen FOR UPDATE WAIT 5;
      BEGIN
        INSERT INTO INV_BALANCE (LOT_ID,LOCATION_ID,QUANTITY,RESERVED) VALUES (v_gti.LOT_ID,p_ubicacion,0,0);
      EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;
      SELECT QUANTITY INTO v_cantidad FROM INV_BALANCE
        WHERE LOT_ID = v_gti.LOT_ID AND LOCATION_ID = p_ubicacion FOR UPDATE WAIT 5;
      v_total_cant := v_total_cant + v_diff.QUANTITY;
      v_total_valor := v_total_valor + v_importe;
      UPDATE INV_BALANCE SET QUANTITY = v_cantidad + v_diff.QUANTITY
        WHERE LOT_ID = v_gti.LOT_ID AND LOCATION_ID = p_ubicacion;
      UPDATE INV_VALUATION SET QUANTITY = v_total_cant, TOTAL_VALUE = v_total_valor
        WHERE PRODUCT_ID = v_producto AND WAREHOUSE_ID = p_almacen;
      INSERT INTO INV_MOVEMENT (OPERATION_ID,TRANSFER_ID,LOT_ID,LOCATION_ID,USER_ID,KIND,QUANTITY,
        PREVIOUS_QTY,NEXT_QTY,UNIT_COST,TOTAL_COST,WAREHOUSE_QTY,WAREHOUSE_VALUE,DOCUMENT,NOTE,HAPPENED_AT)
        VALUES (p_clave,v_gti.ID,v_gti.LOT_ID,p_ubicacion,p_usuario,'ENTRADA',v_diff.QUANTITY,
        v_cantidad,v_cantidad+v_diff.QUANTITY,ROUND(v_importe/v_diff.QUANTITY,6),v_importe,
        v_total_cant,v_total_valor,TRIM(p_documento),TRIM(p_motivo),SYS_EXTRACT_UTC(SYSTIMESTAMP))
        RETURNING ID INTO v_movimiento;
      UPDATE INV_TRANSFER_DIFF
        SET STATUS = 'APROBADA', RESOLUTION = 'INGRESO_SOBRANTE', RESOLVED_VALUE = v_importe,
            MOVEMENT_ID = v_movimiento, RESOLVE_KEY = p_clave, RESOLVE_HASH = p_huella,
            RESOLUTION_DOCUMENT = TRIM(p_documento), RESOLUTION_REASON = TRIM(p_motivo),
            RESOLVED_BY_ID = p_usuario, RESOLVED_AT = SYS_EXTRACT_UTC(SYSTIMESTAMP)
        WHERE ID = p_discrepancia;
      UPDATE INV_TRANSFER SET STATUS = v_diff.PREVIOUS_STATUS WHERE ID = v_gti.ID;
    ELSE
      RAISE_APPLICATION_ERROR(-20123, 'Seleccione una resolución válida para el acta.');
    END IF;
    p_resultado := p_discrepancia;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_resolver_diff;
    RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para otra operación.');
  WHEN OTHERS THEN ROLLBACK TO inicio_resolver_diff; RAISE;
  END;

  PROCEDURE cambiar_calidad_lote(p_clave VARCHAR2, p_huella VARCHAR2, p_usuario NUMBER,
    p_almacen NUMBER, p_lote NUMBER, p_nueva_calidad VARCHAR2, p_documento VARCHAR2,
    p_motivo VARCHAR2, p_resultado OUT NUMBER) IS
    v_permiso NUMBER; v_lote INV_LOT%ROWTYPE; v_prev INV_LOT_QUALITY_EVENT%ROWTYPE; v_reservado NUMBER;
  BEGIN
    SAVEPOINT inicio_calidad_lote;
    IF p_clave IS NULL OR LENGTH(p_clave) <> 36 OR p_huella IS NULL OR LENGTH(p_huella) <> 64 THEN
      RAISE_APPLICATION_ERROR(-20042, 'La confirmación no es válida.');
    END IF;
    SELECT COUNT(*) INTO v_permiso FROM INV_ASSIGNMENT a
      JOIN AUTH_USER u ON u.ID = a.USER_ID
      JOIN INV_WAREHOUSE w ON w.ID = a.WAREHOUSE_ID
      WHERE a.USER_ID = p_usuario AND a.WAREHOUSE_ID = p_almacen
        AND a.ROLE = 'JEFE' AND u.IS_ACTIVE = 1 AND w.ACTIVE = 1;
    IF v_permiso = 0 THEN
      RAISE_APPLICATION_ERROR(-20130, 'Solo jefatura puede cambiar la condición de calidad de un lote.');
    END IF;
    BEGIN
      SELECT * INTO v_lote FROM INV_LOT WHERE ID = p_lote FOR UPDATE WAIT 5;
    EXCEPTION WHEN NO_DATA_FOUND THEN
      RAISE_APPLICATION_ERROR(-20131, 'El lote no existe.');
    END;
    BEGIN
      SELECT * INTO v_prev FROM INV_LOT_QUALITY_EVENT WHERE KEY = p_clave;
      IF v_prev.LOT_ID <> p_lote OR v_prev.CREATED_BY_ID <> p_usuario OR v_prev.PAYLOAD_HASH <> p_huella THEN
        RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para datos diferentes.');
      END IF;
      p_resultado := v_prev.ID; RETURN;
    EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;
    IF p_nueva_calidad IS NULL OR p_nueva_calidad NOT IN ('APTO', 'CUARENTENA', 'RECHAZADO') THEN
      RAISE_APPLICATION_ERROR(-20132, 'Seleccione una condición de calidad válida.');
    END IF;
    IF v_lote.QUALITY = 'RECHAZADO' THEN
      RAISE_APPLICATION_ERROR(-20133, 'Un lote rechazado es terminal y no puede cambiar de condición.');
    END IF;
    IF p_nueva_calidad = v_lote.QUALITY THEN
      RAISE_APPLICATION_ERROR(-20134, 'Seleccione una condición de calidad distinta a la actual.');
    END IF;
    IF p_documento IS NULL OR LENGTH(TRIM(p_documento)) = 0 OR LENGTH(p_documento) > 60
      OR p_motivo IS NULL OR LENGTH(TRIM(p_motivo)) = 0 OR LENGTH(p_motivo) > 240 THEN
      RAISE_APPLICATION_ERROR(-20135, 'Indique documento de respaldo (hasta 60 caracteres) y motivo (hasta 240).');
    END IF;
    IF v_lote.QUALITY = 'APTO' AND p_nueva_calidad IN ('CUARENTENA', 'RECHAZADO') THEN
      v_reservado := 0;
      FOR r IN (SELECT ID, RESERVED FROM INV_BALANCE WHERE LOT_ID = p_lote ORDER BY ID FOR UPDATE WAIT 5) LOOP
        v_reservado := v_reservado + r.RESERVED;
      END LOOP;
      IF v_reservado > 0 THEN
        RAISE_APPLICATION_ERROR(-20136, 'El lote tiene reservas activas; libere o cancele las OT/GTI antes de bloquear su calidad.');
      END IF;
    END IF;
    UPDATE INV_LOT SET QUALITY = p_nueva_calidad WHERE ID = p_lote;
    INSERT INTO INV_LOT_QUALITY_EVENT (KEY, PAYLOAD_HASH, LOT_ID, WAREHOUSE_ID, PREVIOUS_QUALITY,
      NEW_QUALITY, DOCUMENT, REASON, CREATED_BY_ID, CREATED_AT)
      VALUES (p_clave, p_huella, p_lote, p_almacen, v_lote.QUALITY, p_nueva_calidad,
      TRIM(p_documento), TRIM(p_motivo), p_usuario, SYS_EXTRACT_UTC(SYSTIMESTAMP))
      RETURNING ID INTO p_resultado;
  EXCEPTION WHEN DUP_VAL_ON_INDEX THEN
    ROLLBACK TO inicio_calidad_lote;
    RAISE_APPLICATION_ERROR(-20043, 'Esta confirmación ya fue usada para otra operación.');
  WHEN OTHERS THEN ROLLBACK TO inicio_calidad_lote; RAISE;
  END;
END PKG_INVENTARIO;
/
