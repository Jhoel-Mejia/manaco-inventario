"""Recorrido I2 para la QA existente. Solo escribe en MANACO_TEST."""
from uuid import uuid4


def verify_transfers(*, code, login, results, source, destination, location):
    from django.contrib.auth import get_user_model
    from django.db import connection
    from inventory.models import Balance, Location, Lot, Product, Transfer
    from inventory.services import register_movement
    from inventory.transfers import create_transfer, reserve_transfer, dispatch_transfer

    assert connection.settings_dict["USER"] == "MANACO_TEST", "La QA I2 solo escribe en MANACO_TEST."
    product = Product.objects.create(sku="QA-TR", name="Par para transferencia QA", family="Prueba UI", unit="PAR", quantity_step=1)
    lot = Lot.objects.create(product=product, code="QA-TR-LOTE")
    target = Location.objects.filter(warehouse=destination,active=True).first()
    sender = get_user_model().objects.get(username="bodega.cba")
    receiver = get_user_model().objects.get(username="bodega.scz")
    chief = get_user_model().objects.get(username="jefatura")
    for user, warehouse, shelf, quantity, cost in [(sender,source,location,100,10),(receiver,destination,target,20,20)]:
        register_movement(key=uuid4(),user_id=user.pk,warehouse_id=warehouse.pk,lot_id=lot.pk,
            location_id=shelf.pk,kind="ENTRADA",quantity=quantity,unit_cost=cost,document="QA-TR-APERTURA")

    login(8002,"jefatura")
    code(f"""async page => {{
      await page.setViewportSize({{width:1366,height:900}});
      await page.goto('http://127.0.0.1:8002/transferencias/?warehouse={source.pk}');
      await page.getByRole('heading',{{name:'Transferencias',exact:true}}).waitFor();
      await page.getByRole('link',{{name:'Nueva transferencia',exact:true}}).click();
      await page.getByLabel('Almacén de destino:',{{exact:true}}).selectOption('{destination.pk}');
      await page.getByLabel('Producto y lote:',{{exact:true}}).selectOption('{lot.pk}');
      await page.getByLabel('Ubicación de origen:',{{exact:true}}).selectOption('{location.pk}');
      await page.getByLabel('Cantidad a transferir:',{{exact:true}}).fill('60');
      await page.getByLabel('Documento de solicitud:',{{exact:true}}).fill('QA-SOL-TRANSFERENCIA');
      await page.getByRole('button',{{name:'Revisar transferencia',exact:true}}).click();
      await page.getByRole('button',{{name:'Crear y autorizar GTI',exact:true}}).click();
      await page.getByText('Pendiente de reserva',{{exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/transfer-pending.png',fullPage:true}});
      return {{gtiCreated:true}};
    }}""")
    transfer = Transfer.objects.get(lot=lot)
    login(8002,"bodega.cba")
    code(f"""async page => {{
      await page.goto('http://127.0.0.1:8002/transferencias/{transfer.pk}/?warehouse={source.pk}');
      await page.getByRole('link',{{name:'Reservar transferencia',exact:true}}).click();
      await page.getByRole('button',{{name:'Revisar reserva',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar reserva',exact:true}}).click();
      await page.getByText('Reservada',{{exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/transfer-reserved.png',fullPage:true}});
      await page.getByRole('link',{{name:'Despachar transferencia',exact:true}}).click();
      await page.getByLabel('Documento de despacho:',{{exact:true}}).fill('QA-GTI-DESPACHO');
      await page.getByRole('button',{{name:'Revisar despacho',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar despacho',exact:true}}).click();
      await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
      await page.getByRole('link',{{name:'{transfer.number}',exact:true}}).click();
      await page.getByText('En tránsito',{{exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/transfer-transit.png',fullPage:true}});
      return {{reserved:true,dispatched:true}};
    }}""")
    transfer.refresh_from_db()
    assert Balance.objects.get(lot=lot,location=location).quantity == 40
    assert transfer.in_transit == 60
    assert Balance.objects.get(lot=lot,location=target).quantity == 20
    results.append("I2: jefatura crea/autoriza GTI; bodega de origen reserva y despacha 60: origen 40, tránsito 60 y destino 20.")

    login(8002,"bodega.scz")
    code(f"""async page => {{
      await page.goto('http://127.0.0.1:8002/transferencias/{transfer.pk}/?warehouse={destination.pk}');
      await page.getByRole('link',{{name:'Recibir transferencia',exact:true}}).click();
      await page.getByLabel('Cantidad conforme recibida:',{{exact:true}}).fill('61');
      await page.getByLabel('Ubicación de destino:',{{exact:true}}).selectOption('{target.pk}');
      await page.getByLabel('Documento de recepción:',{{exact:true}}).fill('QA-GTI-REC-01');
      await page.getByRole('button',{{name:'Revisar recepción',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar recepción',exact:true}}).click();
      await page.locator('#form-error').waitFor();
      if (await page.getByText('La cantidad recibida debe ser positiva y no superar el pendiente en tránsito.',{{exact:true}}).count() !== 1) throw new Error('Error duplicado');
      if (await page.locator('#id_quantity').inputValue() !== '61') throw new Error('Se perdió cantidad');
      if (await page.locator('#id_document').inputValue() !== 'QA-GTI-REC-01') throw new Error('Se perdió documento');
      if (!await page.locator('#form-error').evaluate(el=>el===document.activeElement)) throw new Error('Error sin foco');
      await page.screenshot({{path:'evidence/transfer-error.png',fullPage:true}});
      await page.getByLabel('Cantidad conforme recibida:',{{exact:true}}).fill('25');
      await page.locator('#id_quantity').focus();
      await page.keyboard.press('Tab');
      if (!await page.locator('#id_location').evaluate(el=>el===document.activeElement)) throw new Error('Orden de teclado incorrecto');
      await page.setViewportSize({{width:390,height:844}});
      if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Desbordamiento móvil');
      await page.screenshot({{path:'evidence/mobile-transfer-receive.png',fullPage:true}});
      await page.getByRole('button',{{name:'Revisar recepción',exact:true}}).press('Enter');
      await page.getByRole('button',{{name:'Confirmar recepción',exact:true}}).press('Enter');
      await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
      await page.getByRole('link',{{name:'{transfer.number}',exact:true}}).click();
      const titleBox = await page.locator('.transfer-movement').first().locator('strong').boundingBox();
      const quantityBox = await page.locator('.transfer-movement').first().locator('span').boundingBox();
      if (!titleBox || !quantityBox || quantityBox.y < titleBox.y + titleBox.height - 1) throw new Error('Documento y cantidad no están separados en móvil');
      await page.screenshot({{path:'evidence/mobile-transfer-partial.png',fullPage:true}});
      return {{preserved:true,keyboard:true,mobile:true,partial:true}};
    }}""")
    transfer.refresh_from_db()
    assert transfer.in_transit == 35 and transfer.received_quantity == 25
    code(f"""async page => {{
      await page.setViewportSize({{width:1366,height:900}});
      await page.getByRole('link',{{name:'Recibir transferencia',exact:true}}).click();
      await page.getByLabel('Cantidad conforme recibida:',{{exact:true}}).fill('35');
      await page.getByLabel('Ubicación de destino:',{{exact:true}}).selectOption('{target.pk}');
      await page.getByLabel('Documento de recepción:',{{exact:true}}).fill('QA-GTI-REC-02');
      await page.getByRole('button',{{name:'Revisar recepción',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar recepción',exact:true}}).click();
      await page.getByRole('heading',{{name:'Todo registrado.',exact:true}}).waitFor();
      await page.screenshot({{path:'evidence/transfer-receipt.png',fullPage:true}});
      await page.getByRole('link',{{name:'{transfer.number}',exact:true}}).click();
      await page.getByText('Recibida',{{exact:true}}).waitFor();
      if (await page.getByRole('link',{{name:'Recibir transferencia',exact:true}}).count()) throw new Error('Sigue ofreciendo recibir');
      await page.screenshot({{path:'evidence/transfer-received.png',fullPage:true}});
      await page.goto('http://127.0.0.1:8002/transferencias/?warehouse={destination.pk}');
      await page.setViewportSize({{width:390,height:844}});
      if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error('Lista móvil desborda');
      await page.screenshot({{path:'evidence/mobile-transfers.png',fullPage:true}});
      return {{received:true,mobileList:true}};
    }}""")
    transfer.refresh_from_db()
    assert transfer.in_transit == 0 and transfer.received_quantity == 60 and transfer.transit_value == 0
    assert Balance.objects.get(lot=lot,location=target).quantity == 80
    results.append("I2: receptor rechaza 61 conservando entradas/foco; teclado y móvil; recibe 25+35 y deja 40/0/80 con GTI y comprobantes enlazados.")

    difference = create_transfer(key=uuid4(),user=chief,source_id=source.pk,destination_id=destination.pk,
        lot_id=lot.pk,location_id=location.pk,quantity=10,document="QA-SOL-DIFERENCIA")
    reserve_transfer(key=uuid4(),user_id=sender.pk,warehouse_id=source.pk,transfer_id=difference.pk)
    dispatch_transfer(key=uuid4(),user_id=sender.pk,warehouse_id=source.pk,transfer_id=difference.pk,document="QA-DESP-DIF")
    code(f"""async page => {{
      await page.setViewportSize({{width:1366,height:900}});
      await page.goto('http://127.0.0.1:8002/transferencias/{difference.pk}/?warehouse={destination.pk}');
      await page.getByRole('link',{{name:'Documentar diferencia',exact:true}}).click();
      await page.getByLabel('Tipo de diferencia:',{{exact:true}}).selectOption('DANADO');
      await page.getByLabel('Cantidad con diferencia:',{{exact:true}}).fill('5');
      await page.getByLabel('Acta de diferencia:',{{exact:true}}).fill('QA-ACTA-TR');
      await page.getByLabel('Motivo:',{{exact:true}}).fill('Daño identificado en inspección de demostración');
      await page.getByRole('button',{{name:'Revisar acta',exact:true}}).click();
      await page.getByRole('button',{{name:'Confirmar acta',exact:true}}).click();
      await page.getByText('Con diferencia',{{exact:true}}).waitFor();
      if (await page.getByRole('link',{{name:'Recibir transferencia',exact:true}}).count()) throw new Error('Diferencia permite recibir');
      await page.screenshot({{path:'evidence/transfer-difference.png',fullPage:true}});
      return {{difference:true}};
    }}""")
    difference.refresh_from_db()
    assert difference.status == Transfer.Status.DIFFERENCE and difference.in_transit == 10
    assert Balance.objects.get(lot=lot,location=target).quantity == 80
    results.append("I2: acta de daño con usuario/motivo; CON_DIFERENCIA conserva cantidad/valor pendientes y bloquea recepción sin crear stock.")
