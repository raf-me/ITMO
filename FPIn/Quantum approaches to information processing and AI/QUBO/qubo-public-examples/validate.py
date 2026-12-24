"""Check a single candidate for one of the public QUBO instances."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


class InvalidSolution(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise InvalidSolution(message)


def indexed(items):
    return {item["id"]: item for item in items}


def complete_assignment(solution, key, expected):
    require(isinstance(solution, dict) and set(solution) == {key}, f"Ожидается поле {key}")
    values = solution[key]
    require(isinstance(values, dict), f"Поле {key} должно быть объектом JSON")
    require(set(values) == set(expected), f"Поле {key} должно содержать все и только исходные ID")
    return values


def exams(instance, solution):
    by_exam = indexed(instance["exams"])
    by_room = indexed(instance["rooms"])
    by_slot = indexed(instance["slots"])
    assignments = complete_assignment(solution, "assignments", by_exam)
    occupied_rooms = set()
    occupied_instructors = set()
    student_periods = defaultdict(set)
    slot_cost = 0

    for exam_id, assignment in assignments.items():
        require(isinstance(assignment, list) and len(assignment) == 2,
                f"Для {exam_id} ожидается пара [slot_id, room_id]")
        slot, room_id = assignment
        exam = by_exam[exam_id]
        require(isinstance(slot, str) and slot in exam["slot_cost"],
                f"Для {exam_id} выбран недоступный слот")
        require(isinstance(room_id, str) and room_id in by_room, f"Неизвестная аудитория у {exam_id}")
        room = by_room[room_id]
        require(slot in room["available_slots"], f"Аудитория {room_id} закрыта в {slot}")
        require(len(exam["students"]) <= room["capacity"], f"Аудитория {room_id} мала для {exam_id}")
        require(not exam["accessible_required"] or room["accessible"],
                f"Экзамену {exam_id} нужна доступная аудитория")
        require((room_id, slot) not in occupied_rooms, f"Аудитория {room_id} дважды занята в {slot}")
        instructor_slot = (exam["instructor"], slot)
        require(instructor_slot not in occupied_instructors,
                f"У преподавателя {exam['instructor']} два экзамена в {slot}")
        occupied_rooms.add((room_id, slot))
        occupied_instructors.add(instructor_slot)

        time = by_slot[slot]
        for student in exam["students"]:
            periods = student_periods[student, time["day"]]
            require(time["period"] not in periods, f"У студента {student} два экзамена в {slot}")
            periods.add(time["period"])
        slot_cost += exam["slot_cost"][slot]

    consecutive_pairs = sum(period + 1 in periods for periods in student_periods.values()
                            for period in periods)
    return {"slot_cost": slot_cost,
            "consecutive_cost": consecutive_pairs * instance["consecutive_penalty"]}


def charging(instance, solution):
    by_bus = indexed(instance["buses"])
    schedules = complete_assignment(solution, "charging", by_bus)
    power = [0] * len(instance["tariff"])
    active = [0] * len(power)

    for bus_id, slots in schedules.items():
        bus = by_bus[bus_id]
        require(isinstance(slots, list), f"Для {bus_id} ожидается список слотов")
        require(all(type(slot) is int and bus["arrival"] <= slot < bus["departure"] for slot in slots),
                f"У автобуса {bus_id} есть зарядка вне окна стоянки или нецелый индекс")
        require(len(slots) == bus["required_slots"] and len(set(slots)) == len(slots),
                f"У автобуса {bus_id} неверное число различных слотов зарядки")
        for slot in slots:
            active[slot] += 1
            power[slot] += bus["power_kw"]

    for slot, load in enumerate(power):
        require(active[slot] <= instance["chargers"], f"Зарядных постов не хватает в слоте {slot}")
        require(load <= instance["power_cap_kw"][slot], f"Превышена мощность в слоте {slot}")

    return {"energy_cost": sum(load * tariff for load, tariff in zip(power, instance["tariff"])),
            "peak_cost": instance["peak_weight"] * sum(load * load for load in power)}


def cloud(instance, solution):
    by_service = indexed(instance["services"])
    by_node = indexed(instance["nodes"])
    placements = complete_assignment(solution, "placement", by_service)
    used_cpu = Counter()
    used_ram = Counter()
    group_zones = defaultdict(set)

    for service_id, node_id in placements.items():
        service = by_service[service_id]
        require(isinstance(node_id, str) and node_id in service["allowed_nodes"],
                f"Узел недоступен для сервиса {service_id}")
        node = by_node[node_id]
        used_cpu[node_id] += service["cpu"]
        used_ram[node_id] += service["ram"]
        require(used_cpu[node_id] <= node["cpu"], f"Превышена ёмкость CPU на {node_id}")
        require(used_ram[node_id] <= node["ram"], f"Превышена ёмкость RAM на {node_id}")

        group = service["replica_group"]
        if group is not None:
            require(node["zone"] not in group_zones[group],
                    f"Две реплики группы {group} в зоне {node['zone']}")
            group_zones[group].add(node["zone"])

    traffic_cost = 0
    for flow in instance["flows"]:
        source, target = placements[flow["from"]], placements[flow["to"]]
        if source != target:
            same_zone = by_node[source]["zone"] == by_node[target]["zone"]
            rate = instance["same_zone_rate"] if same_zone else instance["cross_zone_rate"]
            traffic_cost += flow["volume"] * rate

    return {"activation_cost": sum(by_node[node_id]["activation_cost"] for node_id in used_cpu),
            "traffic_cost": traffic_cost}


VALIDATORS = {"exams": exams, "charging": charging, "cloud": cloud}


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"Повтор ключа JSON {key}")
        obj[key] = value
    return obj


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path)
    parser.add_argument("solution", type=Path)
    args = parser.parse_args()

    try:
        instance = read_json(args.instance)
        solution = read_json(args.solution)
        require(isinstance(instance, dict) and instance.get("version") == 1,
                "Ожидается вход версии 1")
        task = instance.get("task")
        require(isinstance(task, str) and task in VALIDATORS, "Неизвестная задача")
        parts = VALIDATORS[task](instance, solution)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"valid": False, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({"valid": True, "cost": sum(parts.values()), "components": parts}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
