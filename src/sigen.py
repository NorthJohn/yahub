import time,base64,math,json,asyncio,logging
from typing import Any, Optional

import aiohttp

from yahub_types import Msg

class SigenCloud:
  """Yahub interface for polling the Sigenergy OpenAPI."""

  def __init__(self, yahub, config, root):
    self.yahub = yahub
    self.config = config
    self.root = root
    self.logger = logging.getLogger(root)
    self.app_key = config.get(root, "app_key")
    self.app_secret = config.get(root, "app_secret")
    self.system_id = config.get(root, "system_id", None)
    self.system_ids = config.get(root, "system_ids", [])
    self.serial_number = config.get(root, "serial_number")
    self.region = config.get(root, "region", "eu")
    self.base_url = config.get(
      root, "base_url", "https://api-eu.sigencloud.com"
    ).rstrip("/")
    self.poll_interval_s = max(config.get(root, "poll_interval_s", 310), 305)

    self._session: Optional[aiohttp.ClientSession] = None
    self._access_token: Optional[str] = None
    self._token_expires_at: float = 0.0
    self._token_lock = asyncio.Lock()

  @staticmethod
  def _unwrap_data(payload: dict[str, Any]) -> Any:
    """Handles Sigen's occasional double-encoded JSON strings in 'data'."""
    if payload.get("code") != 0:
      raise RuntimeError(f"Sigen API error {payload.get('code')}: {payload.get('msg')}")
    data = payload.get("data")
    if isinstance(data, str):
      try:
        return json.loads(data)
      except json.JSONDecodeError:
        return data
    return data

  async def _ensure_token(self) -> None:
    """Authenticates with AppKey:AppSecret under a lock so parallel requests share one token."""
    async with self._token_lock:
      if self._access_token and time.monotonic() < (self._token_expires_at - 300):
        return

      assert self._session is not None
      raw_creds = f"{self.app_key}:{self.app_secret}".encode("utf-8")
      b64_creds = base64.b64encode(raw_creds).decode("ascii")

      headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "sigen-region": self.region,
      }
      async with self._session.post(
        f"{self.base_url}/openapi/auth/login/key",
        headers=headers,
        json={"key": b64_creds},
      ) as resp:
        resp.raise_for_status()
        data = self._unwrap_data(await resp.json())

      self._access_token = data["accessToken"]
      expires_in = int(data.get("expiresIn", 43200))
      self._token_expires_at = time.monotonic() + expires_in
      self.logger.info("Authenticated with Sigen Cloud (token valid for %ss)", expires_in)

  async def _request(
    self, method: str, path: str, json_body: Optional[dict[str, Any]] = None
  ) -> Any:
    await self._ensure_token()
    assert self._session is not None
    headers = {
      "Authorization": f"Bearer {self._access_token}",
      "Content-Type": "application/json",
      "Accept": "application/json",
      "sigen-region": self.region,
    }
    async with self._session.request(
      method, f"{self.base_url}{path}", headers=headers, json=json_body
    ) as resp:
      resp.raise_for_status()
      return self._unwrap_data(await resp.json())

  async def _discover_system_id(self) -> str:
    """Fetches the first available system_id if none was explicitly provided."""
    if self.system_ids:
      try:
        await self.onboard_station(self.system_ids)
        await asyncio.sleep(1.5)
      except RuntimeError as exc:
        if "1201" in str(exc) or "Access restriction" in str(exc):
          sys_id = self.system_ids[0]
          self.logger.info("Using configured Sigen system_id=%s after onboarding was restricted", sys_id)
          return sys_id
        raise
    try:
      systems = await self._request("GET", "/openapi/system")
    except RuntimeError as exc:
      if self.system_ids and ("1201" in str(exc) or "Access restriction" in str(exc)):
        sys_id = self.system_ids[0]
        self.logger.info("Using configured Sigen system_id=%s after system discovery was restricted", sys_id)
        return sys_id
      raise
    if not systems:
      if self.system_ids:
        sys_id = self.system_ids[0]
        self.logger.info("Using configured Sigen system_id=%s after system discovery returned no systems", sys_id)
        return sys_id
      raise RuntimeError("No Sigenergy systems found for this AppKey.")

    if isinstance(systems, dict):
      for key in ("systemList", "systems", "list", "data"):
        nested = systems.get(key)
        if isinstance(nested, list):
          systems = nested
          break
      else:
        systems = [systems]
    if not isinstance(systems, list):
      raise RuntimeError(f"Unexpected /openapi/system response: {systems}")

    first = systems[0]
    if not isinstance(first, dict):
      raise RuntimeError(f"Unexpected system entry: {first}")
    sys_id = (
      first.get("systemId")
      or first.get("system_id")
      or first.get("stationId")
      or first.get("stationCode")
      or first.get("id")
    )
    if not sys_id:
      raise RuntimeError(f"Could not extract systemId from response: {first}")
    self.logger.info("Discovered Sigen system_id=%s", sys_id)
    return sys_id

  async def onboard_station(self, system_ids: Optional[list[str]] = None) -> Any:
    """Onboards one or more station IDs via POST /openapi/board/onboard."""
    ids = system_ids or ([self.system_id] if self.system_id else [])
    if not ids:
      raise ValueError("No system_id provided for onboarding.")

    result = await self._request("POST", "/openapi/board/onboard", json_body=ids)
    self.logger.info("Onboarding response for %s: %s", ids, result)   # 1116 means already onboarded.
    return result

  @staticmethod
  def _measurement_for_field(name: str) -> str:
    normalized = "".join(character for character in name.lower() if character.isalnum())
    if "voltage" in normalized or "volt" in normalized:
      return "voltage"
    if "current" in normalized or "ampere" in normalized:
      return "current"
    if "energy" in normalized:
      return "energy"
    if "factor" in normalized:
      return "pf"
    if "power" in normalized or "watt" in normalized:
      return "power"
    if "temperature" in normalized or "temp" in normalized:
      return "temperature"
    if "bat" in normalized or "soc" in normalized:
      return "battery"

    return "mixed"

  @staticmethod
  def _field_name_without_measurement_suffix(field_name: str, measurement: str) -> str:
    suffixes = {
      "voltage": ("voltage", "volt"),
      "current": ("current", "ampere", "amp"),
      "power": ("power", "watt")
    }.get(measurement, ())

    normalized_name = field_name.lower()
    for suffix in suffixes:
      if normalized_name.endswith(suffix):
        base = field_name[:-len(suffix)].rstrip(" _-.:")
        return base or field_name
    return field_name

  @staticmethod
  def _numeric_string(value: Any) -> Any:
    if isinstance(value, str):
      try:
        return float(value)
      except ValueError:
        pass
    return value

  @classmethod
  def _flatten_fields(cls, value: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Flatten API objects into Influx-compatible scalar fields."""
    if isinstance(value, dict):
      label = next(
        (value[key] for key in ("name", "field", "key", "parameter", "param", "code", "pointName")
         if isinstance(value.get(key), str)),
        None,
      )
      field_value = next(
        (value[key] for key in ("value", "val", "realValue", "dataValue") if key in value),
        None,
      )
      if label is not None and field_value is not None and not isinstance(field_value, (dict, list)):
        return [(label, field_value)]

      fields: list[tuple[str, Any]] = []
      for key, child in value.items():
        child_prefix = f"{prefix}_{key}" if prefix else str(key)
        fields.extend(cls._flatten_fields(child, child_prefix))
      return fields
    if isinstance(value, list):
      fields = []
      for index, child in enumerate(value):
        child_prefix = f"{prefix}_{index}" if prefix else str(index)
        fields.extend(cls._flatten_fields(child, child_prefix))
      return fields
    if prefix and value is not None and isinstance(value, (str, int, float, bool)):
      return [(prefix, value)]
    return []

  async def poll_once(self) -> dict[str, Any]:
    """Collects cloud data into flat Influx measurement snapshots."""
    # Ensure we have a valid token before issuing any requests
    await self._ensure_token()

    if not self.system_id:
      self.system_id = await self._discover_system_id()

    onboard_attempted = False

    async def _safe_get(path: str) -> Any:
      nonlocal onboard_attempted
      try:
        return await self._request("GET", path)
      except aiohttp.ClientResponseError as exc:
        if exc.status == 403 and not onboard_attempted:
          onboard_attempted = True
          self.logger.warning(
            "HTTP 403 on %s; attempting onboard_station() for %s",
            path,
            self.system_id,
          )
          try:
            await self.onboard_station()
            await asyncio.sleep(1.5)  # Allow propagation + avoid rate limit
            return await self._request("GET", path)
          except Exception as retry_exc:
            self.logger.error("Retry after onboarding failed on %s: %s", path, retry_exc)
            return retry_exc
        return exc
      except Exception as exc:
        return exc

    systems = await _safe_get("/openapi/system")
    station_meta: dict[str, Any] = {}
    if isinstance(systems, list):
      station_meta = next(
        (s for s in systems if (s.get("systemId") or s.get("id")) == self.system_id),
        {},
      )

    devices = await _safe_get(f"/openapi/system/{self.system_id}/devices")
    energy_flow = await _safe_get(f"/openapi/systems/{self.system_id}/energyFlow")
    realtimeinfo = await _safe_get(
      f"/openapi/systems/{self.system_id}/devices/{self.serial_number}/realtimeInfo"
    )

    snapshots: dict[str, dict[str, Any]] = {
      "voltage": {},
      "current": {},
      "power": {},
      "pf": {},
      "energy": {},
      "battery": {},
      "temperature": {},
      "mixed": {
        "timestamp_utc": time.time(),
        "system_id": self.system_id,
      },
    }

    for source_name, payload in (("energy_flow", energy_flow), ("realtimeinfo", realtimeinfo)):
      if isinstance(payload, Exception):
        snapshots["mixed"][f"{source_name}_error"] = str(payload)
        continue
      for field_name, field_value in self._flatten_fields(payload):
        field_name = field_name.removeprefix("realTimeInfo_")
        if source_name == "realtimeinfo":
          field_value = self._numeric_string(field_value)
        measurement = self._measurement_for_field(field_name)
        field_name = self._field_name_without_measurement_suffix(field_name, measurement)
        snapshots[measurement][field_name] = field_value
      if payload is not None:
        snapshots["mixed"][f"raw_{source_name}"] = json.dumps(payload, default=str)

    for field_name, payload in (("raw_devices", devices), ("raw_station_meta", station_meta)):
      if isinstance(payload, Exception):
        snapshots["mixed"][f"{field_name}_error"] = str(payload)
      else:
        snapshots["mixed"][field_name] = json.dumps(payload, default=str)

    return snapshots

  def _route_snapshots(self, snapshots: dict[str, dict[str, Any]]) -> None:
    timestamp = snapshots["mixed"].get("timestamp_utc", time.time())
    timestamp = math.floor(timestamp)   # round to nearest second
    msgs = []
    cov = self.config.get(self.root, "cov", {})
    for measurement, fields in snapshots.items():
      if measurement == "mixed":
        continue
      if not fields:
        continue
      msg = Msg(f"{self.root}/{measurement}", fields, self.root)
      msg.timestamp = timestamp
      msg.measurement = measurement
      
      # don't set fields here, the fields will be pruned in downsampler.digest() 
      # and then set in Msg.prepareDataForInflux() before dispatching to the consumer
      
      # msg.fields = fields  
      msg.tags = {}

      if measurement in cov:
        msg.reportOnDiff = cov[measurement]
      msg.maxPeriodSecs = 24 * 60 * 60   # force at least one message per day
      msgs.append(msg)
    self.yahub.route(msgs)

  async def run(self) -> None:
    """Poll Sigen and route each measurement until the TaskGroup cancels this task."""
    timeout = aiohttp.ClientTimeout(total=20)
    try:
      async with aiohttp.ClientSession(timeout=timeout) as session:
        self._session = session
        self.logger.info("Sigen Cloud poller started")
        while True:
          cycle_start = time.monotonic()
          try:
            self._route_snapshots(await self.poll_once())
          except asyncio.CancelledError:
            raise
          except Exception as exc:
            self.logger.exception("Sigen cloud poll failed: %s", exc)

          sleep_for = max(1.0, self.poll_interval_s - (time.monotonic() - cycle_start))
          await asyncio.sleep(sleep_for)
    except asyncio.CancelledError:
      self.logger.info("Sigen Cloud poller stopped")
      raise
    finally:
      self._session = None