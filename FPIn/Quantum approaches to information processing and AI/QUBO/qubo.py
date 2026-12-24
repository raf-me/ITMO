import argparse
import itertools
import json
import math
import os
import random
import sys
import time
from collections import defaultdict


class Model:
    # Переводит ID в индексы, определяет допустимые узлы и вычисляет коэффициенты трафика и штрафов.
    def __init__(self, data):
        self.nodes, self.services = data["nodes"], data["services"]
        self.N, self.S = len(self.nodes), len(self.services)
        ni = {v["id"]: k for k, v in enumerate(self.nodes)}
        si = {v["id"]: k for k, v in enumerate(self.services)}
        zones = {z: k for k, z in enumerate(dict.fromkeys(n["zone"] for n in self.nodes))}
        self.zone = [zones[n["zone"]] for n in self.nodes]
        self.Z = len(zones)
        group_ids = {}
        self.group_index = []
        for service in self.services:
            group = service.get("replica_group")
            index = -1 if group is None else group_ids.setdefault(group,len(group_ids))
            self.group_index.append(index)
        self.group_count = len(group_ids)
        self.cap = [n["cpu"] for n in self.nodes]
        self.mem = [n["ram"] for n in self.nodes]
        self.cpu = [s["cpu"] for s in self.services]
        self.ram = [s["ram"] for s in self.services]
        self.d = []
        self.fixed = {}
        pending = []
        for i,service in enumerate(self.services):
            nodes = [n for n in dict.fromkeys(ni[k] for k in service["allowed_nodes"])
                     if self.cpu[i] <= self.cap[n] and self.ram[i] <= self.mem[n]]
            self.d.append(nodes)
            if len(nodes) == 1:
                pending.append(i)
            elif not nodes:
                raise ValueError("Для сервиса нет подходящего узла")
        if pending:
            self.propagate(pending)
        self.cpu_table = penalty_rows(self.cpu,self.cap)
        self.ram_table = penalty_rows(self.ram,self.mem)
        self.f = [n["activation_cost"] for n in self.nodes]
        self.a, self.b = data["same_zone_rate"], data["cross_zone_rate"]
        edges = [defaultdict(int) for _ in self.services]
        total_volume = 0
        for flow in data["flows"]:
            i,j = si[flow["from"]], si[flow["to"]]
            if i != j:
                total_volume += flow["volume"]
                edges[i][j] += flow["volume"]
                edges[j][i] += flow["volume"]
        zone_difference = self.a-self.b
        self.edges = [[(j,w,w*self.a,w*zone_difference,w*self.b) for j,w in row.items()]
                      for row in edges]
        self.degree = [sum(e.values()) for e in edges]
        self.P = 1 + sum(self.f) + max(self.a,self.b)*total_volume

    # Фиксирует вынужденные назначения и исключает варианты, которые они блокируют по ресурсам или зоне.
    def propagate(self, pending):
        domains = [set(nodes) for nodes in self.d]
        free_cpu = self.cap.copy()
        free_ram = self.mem.copy()
        by_node = [[] for _ in self.nodes]
        by_group_zone = defaultdict(list)
        for i, nodes in enumerate(self.d):
            g = self.group_index[i]
            for n in nodes:
                by_node[n].append(i)
                if g >= 0:
                    by_group_zone[g, self.zone[n]].append((i, n))
        by_cpu = [sorted(row, key=self.cpu.__getitem__) for row in by_node]
        by_ram = by_node
        for row in by_ram:
            row.sort(key=self.ram.__getitem__)

        # Убирает узел из вариантов сервиса. Если остался один вариант, ставит сервис в очередь на фиксацию.
        def exclude(i, n):
            domain = domains[i]
            if i in self.fixed or n not in domain:
                return
            domain.remove(n)
            if not domain:
                raise ValueError("Для сервиса нет подходящего узла")
            if len(domain) == 1:
                pending.append(i)

        for i in pending:
            n = next(iter(domains[i]))
            self.fixed[i] = n
            free_cpu[n] -= self.cpu[i]
            free_ram[n] -= self.ram[i]
            row = by_cpu[n]
            while row and self.cpu[row[-1]] > free_cpu[n]:
                exclude(row.pop(), n)
            row = by_ram[n]
            while row and self.ram[row[-1]] > free_ram[n]:
                exclude(row.pop(), n)
            g = self.group_index[i]
            if g >= 0:
                for j, other in by_group_zone.pop((g, self.zone[n]), ()):
                    exclude(j, other)
        self.d = [[n for n in nodes if n in domain]
                  for nodes, domain in zip(self.d, domains)]


class State:
    __slots__ = ("p","count","cpu","ram","group_row","node_w","zone_w","assigned_w","cost","bad","need_cpu","need_ram","zones","fees","edges","cpu_table","ram_table")

    # Создаёт пустое размещение со свободными ресурсами и нулевыми счётчиками трафика и реплик.
    def __init__(self,m):
        self.need_cpu,self.need_ram = m.cpu,m.ram
        self.zones,self.fees = m.zone,m.f
        self.edges = m.edges
        self.cpu_table,self.ram_table = m.cpu_table,m.ram_table
        self.p = [-1]*m.S
        self.count = [0]*m.N
        self.cpu, self.ram = m.cap.copy(), m.mem.copy()
        group_rows = [[0]*m.Z for _ in range(m.group_count)]
        self.group_row = [group_rows[k] if k>=0 else None for k in m.group_index]
        self.node_w = [[0]*m.N for _ in m.services]
        self.zone_w = [[0]*m.Z for _ in m.services]
        self.assigned_w = [0]*m.S
        self.cost = self.bad = 0

    # Возвращает прирост стоимости и штрафа при добавлении сервиса i на узел n, не меняя размещение.
    def addition(self,i,n):
        z = self.zones[n]
        bad = self.cpu_table[i][self.cpu[n]]+self.ram_table[i][self.ram[n]]
        group = self.group_row[i]
        if group is not None:
            bad += group[z]
        cost = self.assigned_w[i]+self.zone_w[i][z]-self.node_w[i][n]
        if self.count[n] == 0:
            cost += self.fees[n]
        return cost,bad

    # Добавляет сервис при sign = 1 или снимает при sign = -1. Обновляет ресурсы, реплики и трафик соседей.
    def update(self,i,n,sign,delta):
        self.cost += delta[0]
        self.bad += delta[1]
        self.count[n] += sign
        self.cpu[n] -= sign*self.need_cpu[i]
        self.ram[n] -= sign*self.need_ram[i]
        z = self.zones[n]
        group = self.group_row[i]
        if group is not None:
            group[z] += sign
        node_w,zone_w,assigned = self.node_w,self.zone_w,self.assigned_w
        for j,_,node,zone,cross in self.edges[i]:
            node_w[j][n] += sign*node
            zone_w[j][z] += sign*zone
            assigned[j] += sign*cross
        self.p[i] = n if sign==1 else -1

    # Переносит сервис между узлами и пересчитывает только затронутые слагаемые стоимости и штрафов.
    def move(self,i,old,new):
        za,zb = self.zones[old],self.zones[new]
        local,zone = self.node_w[i],self.zone_w[i]
        self.cost += zone[zb]-zone[za]-local[new]+local[old]
        if self.count[old]==1:
            self.cost -= self.fees[old]
        if self.count[new]==0:
            self.cost += self.fees[new]
        self.count[old] -= 1
        self.count[new] += 1
        cpu,ram = self.need_cpu[i],self.need_ram[i]
        self.cpu[old] += cpu
        self.ram[old] += ram
        tc,tr = self.cpu_table[i],self.ram_table[i]
        self.bad += tc[self.cpu[new]]+tr[self.ram[new]]-tc[self.cpu[old]]-tr[self.ram[old]]
        self.cpu[new] -= cpu
        self.ram[new] -= ram
        if za == zb:
            for j,_,node_cost,_,_ in self.edges[i]:
                row = self.node_w[j]
                row[old] -= node_cost
                row[new] += node_cost
        else:
            group = self.group_row[i]
            if group is not None:
                self.bad += 1-group[za]+group[zb]
                group[za] -= 1
                group[zb] += 1
            for j,_,node_cost,zone_cost,_ in self.edges[i]:
                row = self.node_w[j]
                row[old] -= node_cost
                row[new] += node_cost
                row = self.zone_w[j]
                row[za] -= zone_cost
                row[zb] += zone_cost
        self.p[i] = new

    # Оценивает добавление сервиса и сразу применяет его к текущему размещению.
    def add(self,i,n):
        self.update(i,n,1,self.addition(i,n))


# Для каждой уникальной потребности готовит таблицу прироста штрафа в зависимости от свободного ресурса.
def penalty_rows(demands, limits):
    class PenaltyRow(dict):
        # Запоминает потребность в ресурсе для вычисления штрафов по запросу.
        def __init__(self, demand):
            self.demand = demand

        # Вычисляет разницу квадратов перегрузки после и до добавления сервиса. Хранит до 1024 результатов.
        def __missing__(self, free):
            value = max(0, self.demand-free)**2 - max(0, -free)**2
            if len(self) < 1024:
                self[free] = value
            return value

    lo = -sum(demands)
    hi = max(limits, default=0)
    rows = {}
    distinct = set(demands)
    dense = (hi-lo+1)*len(distinct) <= 100000
    for d in distinct:
        if dense:
            rows[d] = [max(0,d-free)**2-max(0,-free)**2
                       for free in range(hi+1)]
            rows[d].extend(d*d-2*d*free for free in range(lo,0))
        else:
            rows[d] = PenaltyRow(d)
    return [rows[d] for d in demands]


# Венгерским алгоритмом назначает репликам разные зоны с минимальной суммой заданных стоимостей.
def zone_matching(cost):
    rows,cols = len(cost),len(cost[0])
    if rows>cols:
        return None
    left,right = [0]*(rows+1),[0]*(cols+1)
    owner,parent = [0]*(cols+1),[0]*(cols+1)
    for i in range(1,rows+1):
        owner[0] = i
        j = 0
        used = [False]*(cols+1)
        slack = [math.inf]*(cols+1)
        while owner[j]:
            used[j] = True
            r = owner[j]
            delta = math.inf
            next_j = 0
            for k in range(1,cols+1):
                if not used[k]:
                    diff = cost[r-1][k-1]-left[r]-right[k]
                    if diff<slack[k]:
                        slack[k],parent[k] = diff,j
                    if slack[k]<delta:
                        delta,next_j = slack[k],k
            if delta==math.inf:
                return None
            for k in range(cols+1):
                if used[k]:
                    left[owner[k]] += delta
                    right[k] -= delta
                else:
                    slack[k] -= delta
            j = next_j
        while j:
            prev = parent[j]
            owner[j] = owner[prev]
            j = prev
    result = [-1]*rows
    for j in range(1,cols+1):
        if owner[j]:
            result[owner[j]-1] = j-1
    return tuple(result)


# Выбирает точный перебор или локальный поиск и передаёт найденные улучшения в emit.
def solve(m, seconds, seed, emit, flush_pending=None):
    end = time.monotonic()+seconds
    rng = random.Random(seed)
    best_cost, best = math.inf, None
    emitted_cost = math.inf
    elite = None

    # Сохраняет копию допустимого размещения, если оно дешевле прежнего рекорда.
    def record(s):
        nonlocal best_cost,best,emitted_cost,elite
        if s.bad==0 and s.cost<best_cost:
            best_cost,best = s.cost,s.p.copy()
            if best_cost < emitted_cost:
                emitted_cost,elite = best_cost,best
                emit(best,best_cost)

    options = [i for i in range(m.S) if len(m.d[i])>1]
    exact_limit = 150000
    states = 1
    for i in options:
        states *= len(m.d[i])
        if states > exact_limit:
            break
    if states <= exact_limit:
        s = State(m)
        for i,n in m.fixed.items():
            s.add(i,n)
        options.sort(key=lambda i:(len(m.d[i]),-m.degree[i]))
        # Перебирает назначения по одному сервису и отсекает ветви, которые уже не могут улучшить рекорд.
        def branch(depth):
            if time.monotonic()>=end:
                return False
            if s.cost>=best_cost:
                return True
            if depth==len(options):
                record(s)
                return True
            i = options[depth]
            choices = []
            for n in m.d[i]:
                cost,bad = s.addition(i,n)
                if bad==0:
                    choices.append((cost,n))
            choices.sort()
            for cost,n in choices:
                if s.cost+cost>=best_cost:
                    break
                s.update(i,n,1,(cost,0))
                complete = branch(depth+1)
                s.update(i,n,-1,(-cost,0))
                if not complete:
                    return False
            return True
        complete = branch(0)
        return best_cost,complete
    by_group = defaultdict(list)
    units = []
    for i in options:
        g = m.group_index[i]
        if g < 0:
            units.append((i,))
        else:
            by_group[g].append(i)
    units.extend(tuple(ids) for ids in by_group.values())
    zones = m.zone
    domains = [tuple((n, zones[n]) for n in nodes) for nodes in m.d]
    cpu_table,ram_table = m.cpu_table,m.ram_table
    activity = max(1, max(m.a, m.b)*sum(m.degree)/max(1, m.S))
    group_neighbors = {u:sum(m.degree[i] for i in u) for u in units}
    difficulty = {u:min(len(m.d[i]) for i in u)/len(u) for u in units}
    permutations = {}
    for k in {len(u) for u in units}:
        if 1<k<=m.Z and math.perm(m.Z,k)<=240:
            permutations[k] = tuple(itertools.permutations(range(m.Z),k))
    indexed_units = [(u,1 << index) for index,u in enumerate(units)]
    sweep_order = indexed_units.copy()

    unit_bits = [0]*m.S
    node_users = [0]*m.N
    max_cpu = [0]*m.N
    max_ram = [0]*m.N
    for unit,bit in indexed_units:
        for i in unit:
            unit_bits[i] = bit
            for n in m.d[i]:
                node_users[n] |= bit
                max_cpu[n] = max(max_cpu[n],m.cpu[i])
                max_ram[n] = max(max_ram[n],m.ram[i])
    flow_users = [0]*m.S
    for i,edges in enumerate(m.edges):
        for j,_,_,_,_ in edges:
            flow_users[i] |= unit_bits[j]
    all_units = (1 << len(units))-1
    dirty = all_units

    # Переносит сервис и отмечает в маске dirty, для каких сервисов и групп нужно заново оценить ходы.
    def move_and_mark(s,i,old,new):
        nonlocal dirty
        affected = flow_users[i]
        if (s.count[old] <= 2 or s.cpu[old] < max_cpu[old]
                or s.ram[old] < max_ram[old]):
            affected |= node_users[old]
        s.move(i,old,new)
        if (s.count[new] <= 2 or s.cpu[new] < max_cpu[new]
                or s.ram[new] < max_ram[new]):
            affected |= node_users[new]
        dirty |= affected

    internal = [()] * m.S
    for ids in by_group.values():
        members = set(ids)
        for i in ids:
            internal[i] = [(j,node,zone) for j,_,node,zone,_ in m.edges[i] if j in members]

    zone_rate = m.a-m.b

    blank_prices = [math.inf]*m.Z
    group_buffers = {size:([blank_prices.copy() for _ in range(size)],
                           [[-1]*m.Z for _ in range(size)], [0]*size)
                     for size in {len(u) for u in units} if size > 1}

    # Выбирает узел для сервиса или разные зоны для реплик с учётом трафика, активации и веса штрафа.
    def assign(s, u, weight, noise=0):
        size = len(u)
        free_cpu, free_ram, count, fees = s.cpu, s.ram, s.count, m.f
        if size == 1:
            i = u[0]
            old = s.p[i]
            cpu,ram = cpu_table[i],ram_table[i]
            if old>=0:
                free_cpu[old] += m.cpu[i]
                free_ram[old] += m.ram[i]
                count[old] -= 1
            old_zone = zones[old] if old>=0 else -1
            node_w,zone_w = s.node_w[i],s.zone_w[i]
            minimum,target,target_zone = math.inf,-1,m.Z
            for n,z in domains[i]:
                price = (zone_w[z]-node_w[n]
                         +(0 if count[n] else fees[n])
                         +weight*(cpu[free_cpu[n]]+ram[free_ram[n]]))
                if noise:
                    price += noise*rng.random()
                if price<minimum or (price==minimum and
                        (n==old or (z!=target_zone and
                         (z==old_zone or (target_zone!=old_zone and z<target_zone))))):
                    minimum,target,target_zone = price,n,z
            if old>=0:
                free_cpu[old] -= m.cpu[i]
                free_ram[old] -= m.ram[i]
                count[old] += 1
            if target==old:
                return False
            if old>=0:
                move_and_mark(s,i,old,target)
            else:
                s.add(i,target)
            return True
        assigned = s.p[u[0]] >= 0
        if assigned:
            for i in u:
                n = s.p[i]
                free_cpu[n] += m.cpu[i]
                free_ram[n] += m.ram[i]
                count[n] -= 1
        prices,choices,old_zones = group_buffers[size]
        best_zones = old_zones if assigned else None
        value = 0 if assigned else math.inf
        for k,i in enumerate(u):
            old_node = s.p[i]
            zone_price = prices[k]
            zone_price[:] = blank_prices
            node_choice = choices[k]
            node_w,zone_w = s.node_w[i],s.zone_w[i]
            cpu,ram = cpu_table[i],ram_table[i]
            if old_node>=0:
                for j,node,zone in internal[i]:
                    n = s.p[j]
                    node_w[n] -= node
                    zone_w[zones[n]] -= zone
            for n,z in domains[i]:
                price = (zone_w[z]-node_w[n]
                         +(0 if count[n] else fees[n])
                         +weight*(cpu[free_cpu[n]]+ram[free_ram[n]]))
                if noise:
                    price += noise*rng.random()
                if price<zone_price[z] or (price==zone_price[z] and n==old_node):
                    zone_price[z],node_choice[z] = price,n
            if old_node>=0:
                for j,node,zone in internal[i]:
                    n = s.p[j]
                    node_w[n] += node
                    zone_w[zones[n]] += zone
            if assigned:
                old_zone = zones[old_node]
                old_zones[k] = old_zone
                value += zone_price[old_zone]
        if size==3 and 3 in permutations:
            first,second,third = prices
            for zs in permutations[3]:
                a,b,c = zs
                total = first[a]+second[b]+third[c]
                if total<value:
                    value,best_zones = total,zs
        elif size==2 and 2 in permutations:
            first,second = prices
            for zs in permutations[2]:
                a,b = zs
                total = first[a]+second[b]
                if total<value:
                    value,best_zones = total,zs
        elif size in permutations:
            for zs in permutations[size]:
                total = sum(row[z] for row,z in zip(prices,zs))
                if total<value:
                    value,best_zones = total,zs
        else:
            zs = zone_matching(prices)
            if zs is not None and sum(row[z] for row,z in zip(prices,zs))<value:
                best_zones = zs
        if best_zones is None:
            raise ValueError("Для группы нет назначения по разным зонам")
        if assigned:
            changed = False
            for i,row,z in zip(u,choices,best_zones):
                n = s.p[i]
                free_cpu[n] -= m.cpu[i]
                free_ram[n] -= m.ram[i]
                count[n] += 1
                if row[z] != n:
                    changed = True
            if changed:
                for i,row,z in zip(u,choices,best_zones):
                    n = s.p[i]
                    if n != row[z]:
                        move_and_mark(s,i,n,row[z])
            return changed
        for i,row,z in zip(u,choices,best_zones):
            s.add(i,row[z])
        return True

    domain_sets = [set(nodes) for nodes in m.d]
    links = []
    for i,edges in enumerate(m.edges):
        for j,w,_,_,_ in edges:
            if j<=i or (m.group_index[i]>=0 and m.group_index[i]==m.group_index[j]):
                continue
            common = [(n,zones[n]) for n in m.d[i] if n in domain_sets[j]
                      and m.cpu[i]+m.cpu[j]<=m.cap[n] and m.ram[i]+m.ram[j]<=m.mem[n]]
            if common:
                links.append((w,i,j,common))
    links.sort(key=lambda edge:-edge[0])

    rates = [[0 if a==b else m.a if zones[a]==zones[b] else m.b
              for b in range(m.N)] for a in range(m.N)] if m.N<=256 else None

    exhausted_pairs = (set(),set())

    # Пробует перенести пару связанных сервисов на общий узел, чтобы снизить общую стоимость.
    def join_services(s, include_colocated=False):
        cache = exhausted_pairs[include_colocated]
        placement = tuple(s.p)
        if placement in cache:
            return False
        changed = False
        for w,i,j,common in links:
            a,b = s.p[i],s.p[j]
            if a == b and not include_colocated:
                continue
            za,zb = zones[a],zones[b]
            zw_i,zw_j = s.zone_w[i],s.zone_w[j]
            nw_i,nw_j = s.node_w[i],s.node_w[j]
            group_i,group_j = s.group_row[i],s.group_row[j]
            if a == b:
                ab = 0
                saving_a = m.f[a] if s.count[a] == 2 else 0
                saving_b = 0
            else:
                ab = m.a if za == zb else m.b
                saving_a = m.f[a] if s.count[a] == 1 else 0
                saving_b = m.f[b] if s.count[b] == 1 else 0
            constant = (w*ab-zw_i[za]-zw_j[zb]
                        +nw_i[a]+nw_j[b]-saving_a-saving_b)
            total_cpu,total_ram = m.cpu[i]+m.cpu[j],m.ram[i]+m.ram[j]
            best_delta,dest = 0,-1
            for n,z in common:
                if a == b == n:
                    continue
                if group_i is not None and z!=za and group_i[z]:
                    continue
                if group_j is not None and z!=zb and group_j[z]:
                    continue
                cpu = m.cpu[j] if n==a else m.cpu[i] if n==b else total_cpu
                ram = m.ram[j] if n==a else m.ram[i] if n==b else total_ram
                if cpu>s.cpu[n] or ram>s.ram[n]:
                    continue
                if rates is None:
                    pair_rate = ((0 if n==a else m.a if z==za else m.b)
                                 +(0 if n==b else m.a if z==zb else m.b))
                else:
                    pair_rate = rates[a][n]+rates[b][n]
                delta = (constant+zw_i[z]+zw_j[z]-nw_i[n]-nw_j[n]
                         -w*pair_rate+(saving_a if n==a else saving_b if n==b else 0)
                         +(0 if s.count[n] else m.f[n]))
                if delta<best_delta:
                    best_delta,dest = delta,n
            if dest>=0:
                for service,source in ((i,a),(j,b)):
                    if source!=dest:
                        s.move(service,source,dest)
                record(s)
                changed = True
        if not changed:
            if len(cache) >= 128:
                cache.clear()
            cache.add(placement)
        return changed

    repack_rng = random.Random(seed ^ 0xD33)

    # Ищет более дешёвое распределение до 12 подвижных сервисов между узлами a и b.
    def repartition(s, a, b):
        if a==b:
            return False
        free = [i for i,n in enumerate(s.p) if n in (a,b)
                and a in domain_sets[i] and b in domain_sets[i]]
        if len(free)<2:
            return False
        if len(free)>12:
            free = repack_rng.sample(free,12)
        free.sort(key=m.degree.__getitem__,reverse=True)
        hosts = (a,b)
        za,zb = zones[a],zones[b]
        rate = m.a if za==zb else m.b
        cpu = [s.cpu[a],s.cpu[b]]
        ram = [s.ram[a],s.ram[b]]
        count = [s.count[a],s.count[b]]
        occupied = {}
        old = [int(s.p[i]==b) for i in free]
        for i,k in zip(free,old):
            cpu[k] += m.cpu[i]
            ram[k] += m.ram[i]
            count[k] -= 1
            g = m.group_index[i]
            if za!=zb and g>=0:
                if g not in occupied:
                    row = s.group_row[i]
                    occupied[g] = [row[za],row[zb]]
                occupied[g][k] -= 1
        positions = {i:k for k,i in enumerate(free)}
        unary = []
        earlier = []
        pair_totals = []
        bound = 0
        for pos,i in enumerate(free):
            from_a = from_b = total = cut = 0
            pairs = []
            for j,w,_,_,_ in m.edges[i]:
                index = positions.get(j)
                if index is None:
                    continue
                if old[index] == 0:
                    from_a += w
                else:
                    from_b += w
                if index < pos:
                    price = rate*w
                    pairs.append((index,price))
                    total += price
                    if old[index] != old[pos]:
                        cut += price
            zone_a,zone_b = (from_a,from_b) if za != zb else (from_a+from_b,from_a+from_b)
            cost_a = s.zone_w[i][za]-s.node_w[i][a]+m.a*from_a-zone_rate*zone_a
            cost_b = s.zone_w[i][zb]-s.node_w[i][b]+m.a*from_b-zone_rate*zone_b
            costs = (cost_a,cost_b)
            unary.append(costs)
            earlier.append(pairs)
            pair_totals.append(total)
            bound += costs[old[pos]]+cut
        size = len(free)
        suffix = [0]*(size+1)
        for t in range(size-1,-1,-1):
            suffix[t] = suffix[t+1]+min(unary[t])
        bound += sum(m.f[n] for k,n in enumerate(hosts) if s.count[n] and count[k]==0)
        choice = old.copy()
        solution = None

        # Поочерёдно примеряет оба узла для каждого сервиса и запоминает лучший допустимый вариант.
        def explore(t,paid):
            nonlocal bound,solution
            if paid+suffix[t]>=bound:
                return
            if t==size:
                bound,solution = paid,choice.copy()
                return
            i = free[t]
            group = occupied.get(m.group_index[i])
            cut_a = sum(w for j,w in earlier[t] if choice[j] == 1)
            cut_b = pair_totals[t]-cut_a
            for k in (old[t],1-old[t]):
                if m.cpu[i]>cpu[k] or m.ram[i]>ram[k] or (group and group[k]):
                    continue
                extra = unary[t][k]+(m.f[hosts[k]] if count[k]==0 else 0)
                extra += cut_b if k else cut_a
                choice[t] = k
                cpu[k] -= m.cpu[i]
                ram[k] -= m.ram[i]
                count[k] += 1
                if group:
                    group[k] += 1
                explore(t+1,paid+extra)
                if group:
                    group[k] -= 1
                count[k] -= 1
                ram[k] += m.ram[i]
                cpu[k] += m.cpu[i]

        explore(0,0)
        if solution is None:
            return False
        for i,k,new in zip(free,old,solution):
            if k!=new:
                s.move(i,hosts[k],hosts[new])
        record(s)
        return True

    # Выбирает пары узлов по связям сервисов и останавливается при первом успешном перераспределении.
    def try_repartition(s):
        if not links:
            return False
        for _ in range(3):
            _,i,j,_ = repack_rng.choice(links)
            if repartition(s,s.p[i],s.p[j]):
                return True
        return False

    close_rng = random.Random(seed ^ 0x57AC)
    locked_hosts = set(m.fixed.values())

    # Пробует освободить узел с 1–4 сервисами, если экономия на активации оправдывает переносы.
    def close_host(s):
        hosts = [n for n,count in enumerate(s.count)
                 if 1 <= count <= 4 and n not in locked_hosts and m.f[n] > 0]
        if not hosts:
            return False
        candidates = close_rng.sample(hosts,min(3,len(hosts)))
        source = max(candidates,key=lambda n:m.f[n]/s.count[n])
        services = [i for i,n in enumerate(s.p) if n==source]
        services.sort(key=lambda i:(len(m.d[i]),-m.degree[i]))
        best = s.cost
        path = []
        plan = ()
        budget = 64
        source_zone = zones[source]

        # Перебирает варианты расселения сервисов с выбранного узла в пределах бюджета поиска.
        def search(depth):
            nonlocal budget,best,plan
            if depth == len(services):
                if s.cost < best and s.bad == 0:
                    best,plan = s.cost,tuple(path)
                return
            i = services[depth]
            group = s.group_row[i]
            options = []
            for n,z in domains[i]:
                if n==source or m.cpu[i]>s.cpu[n] or m.ram[i]>s.ram[n]:
                    continue
                if z!=source_zone and group is not None and group[z]:
                    continue
                price = s.zone_w[i][z]-s.node_w[i][n]+(0 if s.count[n] else m.f[n])
                options.append((price,n))
            options.sort()
            for _,n in options:
                if budget==0 or time.monotonic()>=end:
                    return
                budget -= 1
                s.move(i,source,n)
                path.append(n)
                search(depth+1)
                path.pop()
                s.move(i,n,source)

        search(0)
        if not plan:
            return False
        for i,n in zip(services,plan):
            s.move(i,source,n)
        record(s)
        return True

    pool = []
    limit = 6
    nearby = max(1,m.S//12)
    # Хранит разные решения для перезапусков. Из близких размещений оставляет более дешёвое.
    def retain(cost,placement):
        for k,(v,other) in enumerate(pool):
            if v==cost and placement==other:
                return
            distance = 0
            for a,b in zip(placement,other):
                if a != b:
                    distance += 1
                    if distance > nearby:
                        break
            else:
                if cost<v:
                    pool[k] = (cost,placement.copy())
                return
        if len(pool)<limit:
            pool.append((cost,placement.copy()))
        else:
            k = max(range(limit),key=lambda j:pool[j][0])
            if cost<pool[k][0]:
                pool[k] = (cost,placement.copy())

    first_restart = end-seconds+min(1.0,seconds*0.25)
    stale_epochs = 0
    restarts = 0
    epoch = 0
    while time.monotonic()<end:
        try_closing = epoch%8 == 0
        previous_cost = best_cost
        if best is None or epoch%25==0:
            s = State(m)
            for i,n in m.fixed.items():
                s.add(i,n)
            order = sorted(units,key=lambda u:(difficulty[u]+rng.random()*2,-group_neighbors[u]))
            for u in order:
                assign(s,u,activity*3,activity*0.12)
            record(s)
        else:
            parent = rng.choice(pool)[1] if pool and epoch%4==0 else best
            for i,n in enumerate(parent):
                if s.p[i]!=n:
                    s.move(i,s.p[i],n)
            moved_units = rng.sample(units,max(1,int(len(units)*rng.uniform(0.06,0.28))))
            if len(pool)>1 and epoch%5==1:
                donor = rng.choice(pool)[1]
                for u in moved_units:
                    for i in u:
                        if s.p[i]!=donor[i]:
                            s.move(i,s.p[i],donor[i])
            else:
                for u in moved_units:
                    assign(s,u,activity*0.08,activity*rng.uniform(0.4,1.8))
        weight = activity*rng.uniform(0.015,0.18)
        hard = min(m.P,emitted_cost+1) if restarts else m.P
        dirty = all_units
        penalty_sensitive = 0
        previous_weight = weight
        for sweep in range(24):
            if time.monotonic()>=end:
                return emitted_cost,False
            if (sweep & 3) == 0 and flush_pending is not None:
                flush_pending()
            if sweep in (5,10,15):
                weight = min(hard,weight*3)
            if sweep==19:
                weight = hard
            if weight < previous_weight:
                dirty = all_units
            elif weight > previous_weight:
                dirty |= penalty_sensitive
            previous_weight = weight
            moved = False
            if dirty:
                if dirty.bit_count()*4 < len(units):
                    batch = []
                    pending = dirty
                    while pending:
                        bit = pending & -pending
                        batch.append(indexed_units[bit.bit_length()-1])
                        pending ^= bit
                else:
                    batch = sweep_order
                if len(batch) > 1:
                    rng.shuffle(batch)
                for u,bit in batch:
                    if not (dirty & bit):
                        continue
                    if assign(s,u,weight):
                        moved = True
                        if s.bad == 0 and s.cost < best_cost:
                            record(s)
                    dirty ^= bit
                    if s.bad and any(s.cpu[s.p[i]]<0 or s.ram[s.p[i]]<0 for i in u):
                        penalty_sensitive |= bit
                    else:
                        penalty_sensitive &= ~bit
            if not moved and not s.bad and epoch%3!=2:
                moved = join_services(s,restarts%2 == 1)
                if not moved:
                    moved = try_repartition(s)
                if not moved and try_closing:
                    try_closing = False
                    moved = close_host(s)
                if moved:
                    dirty = all_units
            if not moved:
                if not s.bad or weight==hard:
                    break
                weight = min(hard,weight*2)
        if not s.bad:
            retain(s.cost,s.p)
        stale_epochs = stale_epochs+1 if previous_cost == best_cost else 0
        if stale_epochs >= 80 and best is not None and (restarts or time.monotonic() >= first_restart):
            pool.clear()
            restarts += 1
            if restarts%2:
                best, best_cost = elite, emitted_cost
            else:
                best, best_cost = None, math.inf
            stale_epochs = 0
        epoch += 1
    return emitted_cost,False


# Читает параметры запуска и JSON из stdin, запускает поиск и выводит оставшийся лучший ответ.
def main():
    p = argparse.ArgumentParser(description="Размещение сервисов методом QUBO")
    p.add_argument("--seconds",type=float,default=9.75)
    p.add_argument("--seed",type=int,default=os.environ.get("QUBO_SEED",2026))
    args = p.parse_args()
    m = Model(json.load(sys.stdin))
    started = time.monotonic()
    next_emit = 0.0
    used_bytes = lines = 0
    latest = sent = None
    # Восстанавливает исходные ID и печатает размещение одной строкой JSON с учётом лимитов вывода.
    def publish(ns):
        nonlocal used_bytes,lines,sent
        if lines>=256:
            return
        placement = {s["id"]:m.nodes[n]["id"] for s,n in zip(m.services,ns)}
        line = json.dumps({"placement":placement},separators=(",",":"))
        size = len(line)+1
        if size>128*1024 or used_bytes+size>2*1024*1024:
            return
        print(line,flush=True)
        used_bytes += size
        lines += 1
        sent = ns
    # Выводит накопленное улучшение, когда наступает время следующей публикации.
    def flush_pending():
        nonlocal next_emit
        if latest is sent:
            return
        now = time.monotonic()-started
        if now<next_emit:
            return
        publish(latest)
        if lines:
            limit = min(256,(2*1024*1024)//(used_bytes//lines))
            next_emit = now+args.seconds/max(1,limit-2)
    # Запоминает новый рекорд и передаёт его на вывод с учётом интервала между ответами.
    def emit(ns,cost):
        nonlocal latest
        latest = ns
        flush_pending()
    solve(m,args.seconds,args.seed,emit,flush_pending)
    if latest is not None and latest is not sent:
        publish(latest)

    return int(latest is None)


if __name__=="__main__":
    sys.exit(main())
