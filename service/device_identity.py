"""Independent upstream-device lifecycle, separate from account credentials.

This module never uses a bundled identity, starts a signer or calls a network.
The owner injects a registrar and, for an existing account, a read-only session
validator. Registration must complete with nonzero device and install IDs;
changing ``registered`` in a local file is not a registration result.

The active tuple and its completion receipt live in the same atomic snapshot.
A durable pending seed is written before calling out. A registered candidate is
written before session validation. A fixed backup is written before the primary,
and recovery selects the newest valid generation. Once committed, both copies
hold the same independent tuple and cannot fall back to a shared bundle.

The registrar must reuse the supplied cdid/req_id on retries. A crash between
remote success and local candidate persistence still requires remote idempotency
to guarantee exactly one *remote* registration. This module guarantees a stable
local seed and no repeated registration after a candidate has been persisted.
At most three callback reservations are persisted per installation. A reservation
can be consumed without a callback if storage promotion or execution is interrupted;
it is deliberately not a count of actual network requests or remote allocations.
Identity values and callback exception bodies never appear in error messages.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from types import MappingProxyType
from typing import Callable, Mapping
import uuid
import weakref


SCHEMA_VERSION = 1
REGISTRY_REVISION = 3  # v3 rotates to the current 7.4.7.32 playback-contract identity once.
MIGRATABLE_REVISIONS = frozenset((1, 2))
REGISTRATION_LIMIT = 3  # Durable callback reservations, not a remote-POST counter.
_STATE = "identity_state"
_INTEGRITY = "identity_integrity"
_MAX_FILE_BYTES = 65536
_PHASES = {"pending_registration", "pending_validation", "committed"}
_SESSION_FIELDS = (("normal_session_id", "#1"), ("cold_start_session_id", ""))
_PROFILE_FIELDS = frozenset((
    "aid", "app_name", "package", "version_code", "version_name", "update_version_code", "manifest_version_code",
    "channel", "device_platform", "device_type", "device_brand", "device_manufacturer", "host_abi", "rom_version",
    "os", "os_version", "os_api", "resolution", "dpi", "language", "passport-sdk-version", "user-agent",
    "sdk_version", "sdk_version_code", "sdk_target_version", "sdk_flavor", "git_hash",
    "ac", "ssmix", "dragon_device_type", "pv_player", "compliance_status",
    "need_personal_recommend", "player_so_load", "is_android_pad_screen",
    "is_64_runtime", "is_64_device", "is_x86_device",
))
_ERRORS = {
    "IDENTITY_BUSY", "IDENTITY_CORRUPT", "IDENTITY_SCHEMA_UNSUPPORTED",
    "IDENTITY_STORAGE_UNAVAILABLE", "REGISTRATION_UNAVAILABLE",
    "REGISTRATION_FAILED", "REGISTRATION_REJECTED", "REGISTRATION_LIMIT_REACHED", "SESSION_VALIDATION_REQUIRED",
    "SESSION_VALIDATION_FAILED", "IDENTITY_NOT_COMMITTED",
}


class IdentityError(RuntimeError):
    """A fixed safe code; never retain raw upstream errors or identity values."""
    def __init__(self, code):
        self.code = code if code in _ERRORS else "REGISTRATION_FAILED"
        super().__init__(self.code)


def _identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise IdentityError("REGISTRATION_REJECTED")
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,24}", text) or int(text) <= 0:
        raise IdentityError("REGISTRATION_REJECTED")
    return str(int(text))


def _response_identifier(response, keys):
    present = [_identifier(response[key]) for key in keys if key in response]
    if not present or any(value != present[0] for value in present[1:]):
        raise IdentityError("REGISTRATION_REJECTED")
    return present[0]


class RegistrationResult:
    """A checked nonzero registration response, not a local registered flag.

    The injected transport must first verify its own endpoint/body contract and
    pass the actual HTTP status. Do not construct this from bundled/local data.
    Only identifiers and the bounded registration token survive here; response
    cookies, credentials and bodies do not.
    """
    __slots__ = ("_device_id", "_iid", "_klink_egdi")

    def __init__(self):
        raise TypeError("Use RegistrationResult.from_response")

    @classmethod
    def from_response(cls, response: Mapping, *, http_status: int):
        if (type(http_status) is not int or http_status != 200 or not isinstance(response, Mapping)
                or ("code" in response and (isinstance(response["code"], bool) or response["code"] not in (0, "0")))
                or ("error_code" in response and (isinstance(response["error_code"], bool) or response["error_code"] not in (0, "0")))):
            raise IdentityError("REGISTRATION_REJECTED")
        device_id = _response_identifier(response, ("device_id_str", "device_id"))
        iid = _response_identifier(response, ("install_id_str", "install_id", "iid"))
        klink = response.get("klink_egdi", "")
        if (not isinstance(klink, str) or len(klink) > 256
                or any(ord(char) < 33 or ord(char) > 126 for char in klink)):
            raise IdentityError("REGISTRATION_REJECTED")
        result = object.__new__(cls)
        result._device_id, result._iid, result._klink_egdi = device_id, iid, klink
        return result

    @property
    def klink_egdi(self):
        return self._klink_egdi

    def __repr__(self):
        return "RegistrationResult[private]"


class _Gate:
    def __init__(self):
        self.lock = threading.Lock()


_gates = weakref.WeakValueDictionary()
_gates_guard = threading.Lock()


def _gate_for(path):
    with _gates_guard:
        key = os.path.normcase(str(path))
        gate = _gates.get(key)
        if gate is None:
            gate = _Gate()
            _gates[key] = gate
        return gate


def _canonical(record):
    return json.dumps({key: value for key, value in record.items() if key != _INTEGRITY},
                      ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _session_valid(value):
    return isinstance(value, str) and 0 < len(value) <= 160 and all(33 <= ord(char) <= 126 for char in value)


def _klink_valid(value):
    return (value is None or (isinstance(value, str) and len(value) <= 256
            and all(33 <= ord(char) <= 126 for char in value)))


def _profile(value):
    if not isinstance(value, Mapping) or any(key not in _PROFILE_FIELDS for key in value):
        raise IdentityError("IDENTITY_CORRUPT")
    if any(isinstance(item, bool) or not isinstance(item, (str, int)) or len(str(item)) > 512
           or any(ord(char) < 32 for char in str(item)) for item in value.values()):
        raise IdentityError("IDENTITY_CORRUPT")
    return dict(value)


def _tuple(record, *, cdid_required=False):
    try:
        value = {"device_id": _identifier(record.get("device_id")), "iid": _identifier(record.get("iid"))}
    except IdentityError:
        raise IdentityError("IDENTITY_CORRUPT") from None
    cdid = record.get("cdid")
    if cdid is not None:
        if not _uuid(cdid):
            raise IdentityError("IDENTITY_CORRUPT")
        value["cdid"] = cdid
    elif cdid_required:
        raise IdentityError("IDENTITY_CORRUPT")
    return value


class DeviceIdentityStore:
    """One installation's identity; instantiate with its existing user data root.

    ``ensure_identity(registrar, validator=None, require_session_validation=False)``
    is the only allocating interface. It never returns a legacy tuple as success.
    ``load_identity`` only reads an already committed independent identity.
    ``status`` is credential-free and safe to expose through a diagnostic API.
    Callbacks must not re-enter this store while it owns the installation lock.
    """
    def __init__(self, data_dir, *, lock_timeout=120.0, profile=None, legacy_profile=None,
                 forbidden_identities=(), forbidden_hashes=None):
        self.directory = Path(data_dir).resolve()
        self.path = self.directory / "desktop-device.json"
        self.backup_path = self.directory / "desktop-device.json.bak"
        self.lock_path = self.directory / "desktop-device.lock"
        self.lock_timeout = max(0.0, float(lock_timeout))
        self._last_error = ""
        self._last_error_generation = None
        self.profile = _profile(profile or {})
        self.legacy_profile = _profile(legacy_profile or {})
        self.forbidden_hashes = {"device_id": set(), "iid": set()}
        for identity in forbidden_identities:
            for key in self.forbidden_hashes:
                if identity.get(key):
                    self.forbidden_hashes[key].add(hashlib.sha256(_identifier(identity[key]).encode()).hexdigest())
        if forbidden_hashes is not None:
            for key in self.forbidden_hashes:
                for value in forbidden_hashes.get(key, ()):
                    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
                        raise IdentityError("IDENTITY_CORRUPT")
                    self.forbidden_hashes[key].add(value)

    @contextmanager
    def _exclusive(self):
        gate = _gate_for(self.lock_path)
        if not gate.lock.acquire(timeout=self.lock_timeout):
            raise IdentityError("IDENTITY_BUSY")
        handle = None
        locked = False
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if self.lock_path.is_symlink():
                raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE")
            handle = self.lock_path.open("a+b")
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            deadline = time.monotonic() + self.lock_timeout
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise IdentityError("IDENTITY_BUSY") from None
                    time.sleep(0.025)
            yield
        except OSError:
            raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE") from None
        finally:
            cleanup_failed = False
            try:
                if handle is not None:
                    try:
                        if locked:
                            if os.name == "nt":
                                import msvcrt
                                handle.seek(0)
                                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                            else:
                                import fcntl
                                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        cleanup_failed = True
                    finally:
                        try:
                            handle.close()
                        except OSError:
                            cleanup_failed = True
            finally:
                gate.lock.release()
            if cleanup_failed:
                raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE") from None

    def _atomic_write(self, target, payload):
        pending = target.with_name(target.name + ".tmp")
        try:
            if target.is_symlink() or pending.is_symlink():
                raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE")
            with pending.open("wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(pending, target)
        except OSError:
            raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE") from None

    def _persist(self, record):
        record[_INTEGRITY] = hashlib.sha256(_canonical(record)).hexdigest()
        payload = json.dumps(record, ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8") + b"\n"
        # New validated state is durable in backup before primary promotion.
        self._atomic_write(self.backup_path, payload)
        self._atomic_write(self.path, payload)
        return record

    def _read(self, path, *, allow_legacy):
        try:
            if path.is_symlink():
                raise IdentityError("IDENTITY_CORRUPT")
            with path.open("rb") as handle:
                raw = handle.read(_MAX_FILE_BYTES + 1)
            if len(raw) > _MAX_FILE_BYTES:
                raise IdentityError("IDENTITY_CORRUPT")
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise IdentityError("IDENTITY_CORRUPT")
            state = record.get(_STATE)
            if _STATE not in record:
                if not allow_legacy or _INTEGRITY in record or record.get("source") == "independent":
                    raise IdentityError("IDENTITY_CORRUPT")
                _tuple(record)
                return record, None
            self._validate_snapshot(record)
            return record, None
        except FileNotFoundError:
            return None, None
        except IdentityError as error:
            return None, error.code
        except (ValueError, TypeError, UnicodeError):
            return None, "IDENTITY_CORRUPT"
        except OSError:
            return None, "IDENTITY_STORAGE_UNAVAILABLE"

    @staticmethod
    def _validate_snapshot(record):
        state = record.get(_STATE)
        if not isinstance(state, dict):
            raise IdentityError("IDENTITY_CORRUPT")
        schema, revision = state.get("schema_version"), state.get("registry_revision")
        if type(schema) is not int or type(revision) is not int:
            raise IdentityError("IDENTITY_CORRUPT")
        if schema != SCHEMA_VERSION or revision not in MIGRATABLE_REVISIONS | {REGISTRY_REVISION}:
            raise IdentityError("IDENTITY_SCHEMA_UNSUPPORTED")
        if (type(state.get("generation")) is not int or state["generation"] < 1
                or state.get("phase") not in _PHASES
                or type(state.get("session_validation_required")) is not bool
                or type(state.get("legacy_present")) is not bool):
            raise IdentityError("IDENTITY_CORRUPT")
        attempts = state.get("registration_attempts", 0)
        if type(attempts) is not int or not 0 <= attempts <= REGISTRATION_LIMIT:
            raise IdentityError("IDENTITY_CORRUPT")
        if "error_code" in state and (not isinstance(state["error_code"], str) or state["error_code"] not in _ERRORS):
            raise IdentityError("IDENTITY_CORRUPT")
        if record.get(_INTEGRITY) != hashlib.sha256(_canonical(record)).hexdigest():
            raise IdentityError("IDENTITY_CORRUPT")
        _profile(state.get("registration_profile", {}))
        _profile(record.get("protocol_profile", {}))
        if any(record.get(key) and not _session_valid(record[key]) for key, _ in _SESSION_FIELDS):
            raise IdentityError("IDENTITY_CORRUPT")
        if not _klink_valid(record.get("klink_egdi")):
            raise IdentityError("IDENTITY_CORRUPT")
        seed = state.get("seed")
        if (not isinstance(seed, dict) or set(seed) != {"installation_id", "cdid", "req_id"}
                or not all(_uuid(value) for value in seed.values())):
            raise IdentityError("IDENTITY_CORRUPT")
        phase = state["phase"]
        if phase == "committed":
            identity = _tuple(record, cdid_required=True)
            if (identity["cdid"] != seed["cdid"] or record.get("source") != "independent"
                    or record.get("registered") is not True or state.get("registration_validated") is not True
                    or (state["session_validation_required"] and state.get("session_validated") is not True)
                    or "candidate" in state):
                raise IdentityError("IDENTITY_CORRUPT")
        elif state["legacy_present"]:
            _tuple(record)
        elif any(key in record for key in ("device_id", "iid", "cdid")):
            raise IdentityError("IDENTITY_CORRUPT")
        if phase == "pending_validation":
            candidate = state.get("candidate")
            if (not isinstance(candidate, dict)
                    or _tuple(candidate, cdid_required=True)["cdid"] != seed["cdid"]
                    or not _klink_valid(candidate.get("klink_egdi"))):
                raise IdentityError("IDENTITY_CORRUPT")
        elif phase == "pending_registration" and "candidate" in state:
            raise IdentityError("IDENTITY_CORRUPT")

    def _load(self, *, recover):
        primary, primary_error = self._read(self.path, allow_legacy=True)
        backup, backup_error = self._read(self.backup_path, allow_legacy=False)
        errors = (primary_error, backup_error)
        if "IDENTITY_SCHEMA_UNSUPPORTED" in errors:
            raise IdentityError("IDENTITY_SCHEMA_UNSUPPORTED")
        if "IDENTITY_STORAGE_UNAVAILABLE" in errors:
            # An unreadable copy may contain a newer durable candidate/commit.
            # Never overwrite it using an older readable snapshot.
            raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE")
        candidates = [record for record in (primary, backup) if record is not None]
        if not candidates:
            if any(errors):
                raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE" if "IDENTITY_STORAGE_UNAVAILABLE" in errors else "IDENTITY_CORRUPT")
            return None, False
        generation = lambda record: record.get(_STATE, {}).get("generation", 0)
        record = max(candidates, key=generation)
        if (primary is not None and backup is not None and generation(primary) == generation(backup)
                and _canonical(primary) != _canonical(backup)):
            raise IdentityError("IDENTITY_CORRUPT")
        if primary is not None and backup is not None and _STATE in primary and _STATE in backup:
            self._check_history(primary, backup)
        needs_recovery = _STATE in record and (primary != record or backup != record)
        if recover and needs_recovery:
            self._persist(record)
        return record, needs_recovery

    @staticmethod
    def _check_history(first, second):
        """Recovery may advance one installation, never replace or rewind it."""
        older, newer = sorted((first, second), key=lambda record: record[_STATE]["generation"])
        before, after = older[_STATE], newer[_STATE]
        if before.get("registry_revision") != after.get("registry_revision"):
            if DeviceIdentityStore._valid_revision_upgrade(older, newer):
                return
            raise IdentityError("IDENTITY_CORRUPT")
        order = {"pending_registration": 0, "pending_validation": 1, "committed": 2}
        if (before["seed"] != after["seed"]
                or before["legacy_present"] != after["legacy_present"]
                or before.get("registration_profile", {}) != after.get("registration_profile", {})
                or before.get("registration_attempts", 0) > after.get("registration_attempts", 0)
                or order[before["phase"]] > order[after["phase"]]
                or (before["session_validation_required"] and not after["session_validation_required"])
                or any(older.get(key) and older[key] != newer.get(key) for key, _ in _SESSION_FIELDS)):
            raise IdentityError("IDENTITY_CORRUPT")
        if before["phase"] == "pending_validation":
            successor = after["candidate"] if after["phase"] == "pending_validation" else newer
            if _tuple(before["candidate"], cdid_required=True) != _tuple(successor, cdid_required=True):
                raise IdentityError("IDENTITY_CORRUPT")
        elif before["phase"] == "committed":
            if (_tuple(older, cdid_required=True) != _tuple(newer, cdid_required=True)
                    or older.get("protocol_profile", {}) != newer.get("protocol_profile", {})):
                raise IdentityError("IDENTITY_CORRUPT")
        if before["legacy_present"] and after["phase"] != "committed":
            if (_tuple(older) != _tuple(newer) or older.get("registered") != newer.get("registered")
                    or older.get("protocol_profile", {}) != newer.get("protocol_profile", {})):
                raise IdentityError("IDENTITY_CORRUPT")

    @staticmethod
    def _valid_revision_upgrade(older, newer):
        before, after = older[_STATE], newer[_STATE]
        if (before.get("registry_revision") not in MIGRATABLE_REVISIONS
                or after.get("registry_revision") != REGISTRY_REVISION
                or after.get("migrated_from_revision") != before.get("registry_revision")
                or type(after.get("generation")) is not int
                or after["generation"] <= before.get("generation", 0)):
            return False
        if any(older.get(key) and older[key] != newer.get(key) for key, _ in _SESSION_FIELDS):
            return False
        if before.get("phase") == "committed":
            if after.get("legacy_present") is not True:
                return False
            try:
                old_tuple = _tuple(older, cdid_required=True)
                new_tuple = _tuple(newer, cdid_required=True)
            except IdentityError:
                return False
            if after.get("phase") == "committed":
                return new_tuple != old_tuple
            return new_tuple == old_tuple and older.get("protocol_profile", {}) == newer.get("protocol_profile", {})
        return after.get("legacy_present") is False

    @staticmethod
    def _identity(record):
        state = record[_STATE]
        return {**_tuple(record, cdid_required=True), "registered": True, "source": "independent",
                "installation_id": state["seed"]["installation_id"],
                "protocol_profile": dict(record.get("protocol_profile", {})),
                **{key: record[key] for key, _ in _SESSION_FIELDS if record.get(key)},
                **({"klink_egdi": record["klink_egdi"]} if record.get("klink_egdi") else {})}

    def _pending(self, record, require_session_validation):
        legacy = record is not None
        previous = _tuple(record) if legacy else {}
        if legacy:
            for key, _ in _SESSION_FIELDS:
                if _session_valid(record.get(key)):
                    previous[key] = record[key]
            previous.update(registered=record.get("registered") is True, source="legacy",
                            protocol_profile=_profile(record.get("protocol_profile", self.legacy_profile)))
        record = {**previous, _STATE: {
            "schema_version": SCHEMA_VERSION, "registry_revision": REGISTRY_REVISION,
            "generation": 1, "phase": "pending_registration", "legacy_present": legacy,
            "registration_attempts": 0,
            "session_validation_required": bool(require_session_validation),
            "registration_profile": dict(self.profile),
            "seed": {key: str(uuid.uuid4()) for key in ("installation_id", "cdid", "req_id")},
        }}
        self._sessions(record)
        return self._persist(record)

    @staticmethod
    def _needs_revision_migration(record):
        return (isinstance(record, dict) and isinstance(record.get(_STATE), dict)
                and record[_STATE].get("registry_revision") in MIGRATABLE_REVISIONS)

    def _begin_revision_migration(self, record, require_session_validation):
        """Rotate an installed identity once while keeping the prior tuple usable."""
        state = record[_STATE]
        committed = state.get("phase") == "committed"
        migration = {}
        if committed:
            migration = {
                **_tuple(record, cdid_required=True),
                "registered": True,
                "source": "legacy",
                "protocol_profile": _profile(record.get("protocol_profile", {})),
            }
        for key, _ in _SESSION_FIELDS:
            if _session_valid(record.get(key)):
                migration[key] = record[key]
        migration[_STATE] = {
            "schema_version": SCHEMA_VERSION,
            "registry_revision": REGISTRY_REVISION,
            "generation": state["generation"] + 1,
            "phase": "pending_registration",
            "legacy_present": committed,
            "registration_attempts": 0,
            "session_validation_required": bool(
                require_session_validation or state.get("session_validation_required")),
            "registration_profile": dict(self.profile),
            "seed": {key: str(uuid.uuid4()) for key in ("installation_id", "cdid", "req_id")},
            "migrated_from_revision": state.get("registry_revision"),
            "migrated_from_generation": state.get("generation"),
        }
        self._sessions(migration)
        return self._persist(migration)

    def prepare(self, *, require_session_validation=False):
        """Persist the seed/profile before starting a background registration."""
        with self._exclusive():
            record, _ = self._load(recover=True)
            if record is None or _STATE not in record:
                self._pending(record, require_session_validation)
            elif self._needs_revision_migration(record):
                self._begin_revision_migration(record, require_session_validation)
            elif require_session_validation and not record[_STATE]["session_validation_required"] and record[_STATE]["phase"] != "committed":
                record[_STATE]["session_validation_required"] = True
                record[_STATE]["generation"] += 1
                self._persist(record)
        return self.status()

    def active_identity(self):
        """Read one atomic active snapshot without waiting on the registrar lock.

        A previous active tuple may remain usable while migration is pending;
        its source is explicitly legacy, never an independent-commit receipt.
        This reader performs no recovery writes; prepare/ensure own recovery.
        """
        record, _ = self._load(recover=False)
        state = (record or {}).get(_STATE, {})
        if state.get("phase") == "committed":
            return self._identity(record)
        if record is not None and record.get("registered") is True:
            return {**_tuple(record), "registered": True, "source": "legacy",
                    "protocol_profile": _profile(record.get("protocol_profile", self.legacy_profile)),
                    **{key: record[key] for key, _ in _SESSION_FIELDS if record.get(key)}}
        raise IdentityError("IDENTITY_NOT_COMMITTED")

    def committed_identity(self):
        """Return only the independently registered tuple; never the legacy fallback.

        Search and playback must not bind requests to the previous tuple while
        a revision migration is pending. Account and detail readers keep using
        ``active_identity`` so they remain available during that window.
        """
        record, _ = self._load(recover=False)
        if record is None or record.get(_STATE, {}).get("phase") != "committed":
            raise IdentityError("IDENTITY_NOT_COMMITTED")
        return self._identity(record)

    def _check_candidate(self, candidate, record):
        for key, forbidden in self.forbidden_hashes.items():
            if hashlib.sha256(candidate[key].encode()).hexdigest() in forbidden:
                raise IdentityError("REGISTRATION_REJECTED")
        if record[_STATE]["legacy_present"] and (candidate["device_id"] == _identifier(record["device_id"])
                                                or candidate["iid"] == _identifier(record["iid"])):
            raise IdentityError("REGISTRATION_REJECTED")

    def _sessions(self, record, proposed=None):
        """Fill missing protocol sessions without replacing existing values."""
        changed = False
        proposed = proposed if isinstance(proposed, Mapping) else {}
        for key, suffix in _SESSION_FIELDS:
            if record.get(key):
                if not _session_valid(record[key]):
                    raise IdentityError("IDENTITY_CORRUPT")
                continue
            value = proposed.get(key)
            if value is not None and not _session_valid(value):
                raise IdentityError("IDENTITY_CORRUPT")
            record[key] = value if value else str(uuid.uuid4()) + suffix
            changed = True
        return changed

    def _fail(self, record, code):
        state = record[_STATE]
        if (state["phase"] == "pending_registration"
                and state.get("registration_attempts", 0) >= REGISTRATION_LIMIT
                and code in {"REGISTRATION_FAILED", "REGISTRATION_REJECTED"}):
            code = "REGISTRATION_LIMIT_REACHED"
        state["generation"] += 1
        state["error_code"] = code
        self._persist(record)
        raise IdentityError(code) from None

    def ensure_identity(self, registrar: Callable | None = None, validator: Callable | None = None,
                        *, require_session_validation=False, commit_guard=None):
        record = None
        try:
            with self._exclusive():
                record, _ = self._load(recover=True)
                if record is not None and self._needs_revision_migration(record):
                    record = self._begin_revision_migration(record, require_session_validation)
                if record is not None and record.get(_STATE, {}).get("phase") == "committed":
                    if self._sessions(record):
                        record[_STATE]["generation"] += 1
                        self._persist(record)
                    self._last_error = ""
                    return self._identity(record)
                if record is None or _STATE not in record:
                    record = self._pending(record, require_session_validation)
                state = record[_STATE]
                if require_session_validation and not state["session_validation_required"]:
                    state["session_validation_required"] = True
                    state["generation"] += 1
                    self._persist(record)
                if state["session_validation_required"] and not callable(validator):
                    self._fail(record, "SESSION_VALIDATION_REQUIRED")
                if state["phase"] == "pending_registration":
                    attempts = state.get("registration_attempts", 0)
                    if attempts >= REGISTRATION_LIMIT:
                        self._fail(record, "REGISTRATION_LIMIT_REACHED")
                    if not callable(registrar):
                        self._fail(record, "REGISTRATION_UNAVAILABLE")
                    # Reserve before calling out. Recovery must keep the charge
                    # even if primary promotion or the callback is interrupted.
                    state["registration_attempts"] = attempts + 1
                    state["generation"] += 1
                    self._persist(record)
                    try:
                        result = registrar(MappingProxyType({**state["seed"],
                            "protocol_profile": MappingProxyType(dict(state.get("registration_profile", {})))}))
                        if type(result) is not RegistrationResult:
                            raise IdentityError("REGISTRATION_REJECTED")
                        candidate = {"device_id": _identifier(result._device_id), "iid": _identifier(result._iid),
                                     "cdid": state["seed"]["cdid"]}
                        if result._klink_egdi:
                            candidate["klink_egdi"] = result._klink_egdi
                        self._check_candidate(candidate, record)
                    except IdentityError as error:
                        self._fail(record, error.code)
                    except Exception:
                        self._fail(record, "REGISTRATION_FAILED")
                    state.update(phase="pending_validation", candidate=candidate)
                    state.pop("error_code", None)
                    state["generation"] += 1
                    self._persist(record)
                candidate = dict(state["candidate"])
                self._check_candidate(candidate, record)
                candidate.update(protocol_profile=dict(state.get("registration_profile", {})),
                                 **{key: record[key] for key, _ in _SESSION_FIELDS if record.get(key)})
                session_validated = False
                if callable(validator):
                    try:
                        readonly = MappingProxyType({**candidate, 'protocol_profile':
                            MappingProxyType(dict(candidate.get('protocol_profile', {})))})
                        session_validated = validator(readonly) is True
                    except Exception:
                        session_validated = False
                    if not session_validated:
                        self._fail(record, "SESSION_VALIDATION_FAILED")
                self._sessions(record)
                committed = {**candidate, "registered": True, "source": "independent",
                             **{key: record[key] for key, _ in _SESSION_FIELDS}}
                state = {**state, "phase": "committed", "generation": state["generation"] + 1,
                         "registration_validated": True, "session_validated": session_validated,
                         "committed_at": int(time.time())}
                state.pop("candidate", None)
                state.pop("error_code", None)
                committed[_STATE] = state
                try:
                    with commit_guard() if callable(commit_guard) else nullcontext():
                        self._persist(committed)
                except IdentityError as error:
                    raise IdentityError(error.code) from None
                except OSError:
                    raise IdentityError("IDENTITY_STORAGE_UNAVAILABLE") from None
                except Exception:
                    raise IdentityError("SESSION_VALIDATION_FAILED") from None
                self._last_error = ""
                return self._identity(committed)
        except IdentityError as error:
            self._last_error = error.code
            self._last_error_generation = (record or {}).get(_STATE, {}).get("generation")
            raise

    def load_identity(self):
        """Return only a completed independent identity, never an old fallback."""
        return self.ensure_session_ids()

    def protocol_identity(self):
        """Committed protocol tuple with stable sessions; no state internals."""
        return self.ensure_session_ids()

    def ensure_session_ids(self, proposed=None):
        """Atomically fill only missing sessions; never replace a device tuple.

        ``proposed`` supports the legacy SDK writer seam. Existing values win;
        mismatching identity fields are rejected instead of overwriting state.
        """
        with self._exclusive():
            record, _ = self._load(recover=True)
            if record is None or record.get(_STATE, {}).get("phase") != "committed":
                raise IdentityError("IDENTITY_NOT_COMMITTED")
            if isinstance(proposed, Mapping):
                for key in ("device_id", "iid", "cdid"):
                    if key in proposed and str(proposed[key]) != str(record[key]):
                        raise IdentityError("REGISTRATION_REJECTED")
            if self._sessions(record, proposed):
                record[_STATE]["generation"] += 1
                self._persist(record)
            return self._identity(record)

    def status(self):
        """Read-only status; deliberately contains no IDs, paths or credentials."""
        try:
            record, recovery = self._load(recover=False)
            state = (record or {}).get(_STATE)
            if state is None:
                return {"schemaVersion": SCHEMA_VERSION, "registryRevision": REGISTRY_REVISION,
                        "phase": "legacy" if record else "missing", "migrationRequired": True,
                        "hasActive": record is not None, "hasCandidate": False,
                        "registrationAttempts": 0, "registrationLimit": REGISTRATION_LIMIT,
                        "recoveryRequired": False, "errorCode": self._last_error}
            error_code = state.get("error_code", "")
            if state["phase"] == "committed":
                error_code = ""
            elif state["phase"] == "pending_registration" and state.get("registration_attempts", 0) >= REGISTRATION_LIMIT:
                error_code = "REGISTRATION_LIMIT_REACHED"
            elif self._last_error_generation == state["generation"] and self._last_error:
                error_code = self._last_error
            return {"schemaVersion": SCHEMA_VERSION, "registryRevision": REGISTRY_REVISION,
                    "phase": state["phase"], "migrationRequired": state["phase"] != "committed",
                    "hasActive": state["phase"] == "committed" or state["legacy_present"],
                    "hasCandidate": state["phase"] == "pending_validation", "recoveryRequired": recovery,
                    "registrationAttempts": state.get("registration_attempts", 0),
                    "registrationLimit": REGISTRATION_LIMIT,
                    "errorCode": error_code,
                    "sessionValidationRequired": state["session_validation_required"]}
        except IdentityError as error:
            return {"schemaVersion": SCHEMA_VERSION, "registryRevision": REGISTRY_REVISION,
                    "phase": "blocked", "migrationRequired": True, "hasActive": False,
                    "registrationAttempts": None, "registrationLimit": REGISTRATION_LIMIT,
                    "hasCandidate": False, "recoveryRequired": False, "errorCode": error.code}
