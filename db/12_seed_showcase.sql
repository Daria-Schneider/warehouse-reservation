-- Дополнение стартового набора 05_seed_demo.sql. Запускается однократно через Compose.
DO $$
DECLARE
    done_pick int;
    packed_pick int;
    queue_pick int;
    shortage_pick int;
    instruction int;
    invoice int;
BEGIN
    done_pick := fn_create_request(1,1,'[{"product_id":1,"qty":6}]');
    PERFORM fn_validate_request(1,done_pick,true);
    instruction := (fn_register_instruction(1,done_pick,'ship',1)->>'instruction_id')::int;
    invoice := fn_create_shipment(1,instruction);
    PERFORM fn_shipment_collect(1,invoice);
    PERFORM fn_shipment_ship(1,invoice);

    packed_pick := fn_create_request(1,1,'[{"product_id":2,"qty":6}]');
    PERFORM fn_validate_request(1,packed_pick,true);
    instruction := (fn_register_instruction(1,packed_pick,'ship',1)->>'instruction_id')::int;
    invoice := fn_create_shipment(1,instruction);
    PERFORM fn_shipment_collect(1,invoice);

    queue_pick := fn_create_request(1,1,'[{"product_id":1,"qty":5}]');
    PERFORM fn_validate_request(1,queue_pick,true);
    PERFORM fn_register_instruction(1,queue_pick,'ship',1);

    shortage_pick := fn_create_request(1,1,'[{"product_id":3,"qty":8}]');
    PERFORM fn_validate_request(1,shortage_pick,true);
    PERFORM fn_create_request(1,2,'[{"product_id":5,"qty":4}]');

    PERFORM fn_create_supply(1,2,1,'ООО «Демонстрационная поставка»',current_date-2,'[{"product_id":4,"qty":9}]');
    PERFORM fn_expire_supplies();
END $$;
