import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


class InsufficientInternetBalanceError(Exception):
    """Raised when there are not enough funds to pay for internet usage."""


class JSware:
    """
    JSware: JSON-based network definition and routing library
    with internet traffic and request billing.
    """

    def __init__(
        self,
        balance: float = 100.0,
        rate_per_kb: float = 0.05,
        rate_per_request: float = 0.25,
        state_file: str = "jsware_state.json",
    ) -> None:
        self.balance = float(balance)
        self.rate_per_kb = float(rate_per_kb)
        self.rate_per_request = float(rate_per_request)
        self.state_file = state_file
        self.total_bytes = 0
        self.total_requests = 0
        self.total_spent = 0.0
        self.networks: Dict[str, Dict[str, Any]] = {}
        self.ledger: List[Dict[str, Any]] = []
        self.load_state()

    def create_network_from_json(self, json_data: str | Dict[str, Any]) -> Dict[str, Any]:
        """Creates or updates a network from a JSON string or dictionary."""
        data = json.loads(json_data) if isinstance(json_data, str) else dict(json_data)
        net_id = str(data.get("id") or data.get("name") or "").strip()
        if not net_id:
            raise ValueError("Network JSON must include an 'id' or 'name' field.")

        network = {
            "id": net_id,
            "name": data.get("name", net_id),
            "protocol": data.get("protocol", "http"),
            "nodes": data.get("nodes", []),
            "routes": data.get("routes", {}),
            "active": bool(data.get("active", True)),
            "created_at": data.get("created_at", time.strftime("%Y-%m-%d %H:%M:%S")),
        }
        self.networks[net_id] = network
        self.save_state()
        return network

    def export_network_json(self, net_id: str, indent: int = 2) -> str:
        """Returns a network configuration as a formatted JSON string."""
        if net_id not in self.networks:
            raise KeyError(f"Network '{net_id}' not found.")
        return json.dumps(self.networks[net_id], ensure_ascii=False, indent=indent)

    def add_node(self, net_id: str, node: Dict[str, Any]) -> Dict[str, Any]:
        """Adds a node to an existing JSON network."""
        if net_id not in self.networks:
            raise KeyError(f"Network '{net_id}' not found.")
        self.networks[net_id]["nodes"].append(node)
        self.save_state()
        return self.networks[net_id]

    def top_up(self, amount: float, note: str = "Balance top-up") -> float:
        """Adds credits to pay for internet usage."""
        if amount <= 0:
            raise ValueError("Top-up amount must be greater than zero.")
        self.balance = round(self.balance + float(amount), 4)
        self.ledger.append(
            {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "type": "top_up",
                "amount": round(float(amount), 4),
                "balance_after": self.balance,
                "note": note,
            }
        )
        self.save_state()
        return self.balance

    def calculate_cost(self, num_bytes: int, requests_count: int = 1) -> float:
        """Calculates internet cost based on transferred bytes and request count."""
        kb = max(0, num_bytes) / 1024.0
        cost = (kb * self.rate_per_kb) + (max(0, requests_count) * self.rate_per_request)
        return round(cost, 4)

    def charge_internet(self, num_bytes: int, reason: str, requests_count: int = 1) -> float:
        """Charges for internet usage; raises an error if balance is insufficient."""
        cost = self.calculate_cost(num_bytes, requests_count)
        if self.balance < cost:
            raise InsufficientInternetBalanceError(
                f"Insufficient internet balance: required {cost:.4f}, available {self.balance:.4f}. "
                f"Call top_up(...) to add funds."
            )
        self.balance = round(self.balance - cost, 4)
        self.total_bytes += max(0, num_bytes)
        self.total_requests += max(0, requests_count)
        self.total_spent = round(self.total_spent + cost, 4)
        self.ledger.append(
            {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "type": "charge",
                "bytes": max(0, num_bytes),
                "cost": cost,
                "balance_after": self.balance,
                "reason": reason,
            }
        )
        self.save_state()
        return cost

    def send_packet(
        self, net_id: str, route_key: str, payload: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Sends a JSON packet along a route inside a network.
        If the route points to an HTTP/HTTPS URL, performs a live request and bills traffic.
        If the route is local, bills based on the serialized JSON packet size.
        """
        if net_id not in self.networks:
            raise KeyError(f"Network '{net_id}' not found.")
        net = self.networks[net_id]
        if not net.get("active", True):
            raise RuntimeError(f"Network '{net_id}' is inactive.")

        routes = net.get("routes", {})
        if route_key not in routes:
            raise KeyError(f"Route '{route_key}' not found in network '{net_id}'.")

        target = str(routes[route_key])
        packet_bytes = len(
            json.dumps({"route": route_key, "payload": payload or {}}, ensure_ascii=False).encode("utf-8")
        )

        if target.startswith("http://") or target.startswith("https://"):
            min_cost = self.calculate_cost(packet_bytes, 1)
            if self.balance < min_cost:
                raise InsufficientInternetBalanceError(
                    f"Insufficient funds for network request: need at least {min_cost:.4f}, "
                    f"balance is {self.balance:.4f}."
                )

            req = urllib.request.Request(target, headers={"User-Agent": "JSware/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    body = resp.read()
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Network error on route '{route_key}': {exc}") from exc

            total_xfer = packet_bytes + len(body)
            paid = self.charge_internet(
                total_xfer, reason=f"{net_id}:{route_key} -> {target}", requests_count=1
            )
            return {
                "network": net_id,
                "route": route_key,
                "mode": "remote",
                "bytes_billed": total_xfer,
                "paid": paid,
                "balance": self.balance,
                "response_preview": body[:200].decode("utf-8", errors="replace"),
            }

        paid = self.charge_internet(
            packet_bytes, reason=f"{net_id}:{route_key} [local]", requests_count=1
        )
        return {
            "network": net_id,
            "route": route_key,
            "mode": "local",
            "bytes_billed": packet_bytes,
            "paid": paid,
            "balance": self.balance,
            "payload": payload or {},
        }

    def status(self) -> Dict[str, Any]:
        """Returns a summary of balance, traffic, and configured networks."""
        return {
            "balance": self.balance,
            "rate_per_kb": self.rate_per_kb,
            "rate_per_request": self.rate_per_request,
            "total_bytes": self.total_bytes,
            "total_requests": self.total_requests,
            "total_spent": self.total_spent,
            "networks_count": len(self.networks),
            "network_ids": list(self.networks.keys()),
        }

    def save_state(self) -> None:
        """Saves networks, balance, and ledger to a JSON state file."""
        state = {
            "balance": self.balance,
            "rate_per_kb": self.rate_per_kb,
            "rate_per_request": self.rate_per_request,
            "total_bytes": self.total_bytes,
            "total_requests": self.total_requests,
            "total_spent": self.total_spent,
            "networks": self.networks,
            "ledger": self.ledger[-100:],
        }
        tmp_path = self.state_file + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.state_file)

    def load_state(self) -> None:
        """Loads saved state from the JSON state file if it exists."""
        if not os.path.exists(self.state_file):
            return
        with open(self.state_file, "r", encoding="utf-8") as f:
            state = json.load(f)
        self.balance = float(state.get("balance", self.balance))
        self.rate_per_kb = float(state.get("rate_per_kb", self.rate_per_kb))
        self.rate_per_request = float(state.get("rate_per_request", self.rate_per_request))
        self.total_bytes = int(state.get("total_bytes", 0))
        self.total_requests = int(state.get("total_requests", 0))
        self.total_spent = float(state.get("total_spent", 0.0))
        self.networks = dict(state.get("networks", {}))
        self.ledger = list(state.get("ledger", []))
  
