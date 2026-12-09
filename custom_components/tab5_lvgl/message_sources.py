"""Where a panel's messages come from besides its notify entity.

The panel's Web Admin page asks for them (panel_messages.py, the "config" and
"rule" requests):

- Home Assistant's own notifications (persistent_notification): each one is a
  message on the panel while it exists; dismissed on the panel it is dismissed
  in Home Assistant, and the other way round.
- The panel's rules: a text that shows while an entity's state meets a
  condition for some time. Home Assistant decides; the panel only names the
  entity, and only one it may use anyway.

No Home Assistant import: the notify entity hands in what it needs, so the
rules are unit tested.
"""

from __future__ import annotations

from typing import Any, Callable

from . import panel_messages

# persistent_notification.UpdateType values.
_HA_SHOWN = ("added", "updated", "current")
_HA_GONE = "removed"


def _rule_key(rule: dict[str, Any]) -> tuple:
    return (rule["entity"], rule["when"], rule["value"].casefold(), rule["for"])


class MessageSources:
    """One panel's Home Assistant notifications and rules.

    add(text, message_id, icon, color, source, quiet) and remove(message_id)
    change the panel's list; the others reach Home Assistant:
      get_state(entity_id) -> str | None
      track_states(entity_ids, callback(entity_id)) -> unsubscribe
      call_later(seconds, callback()) -> cancel
      register_ha(callback(update_type, notifications)) -> unsubscribe
      current_ha() -> {notification_id: {"message", "title"}}
      dismiss_ha(notification_id)
      may_watch(entity_id) -> bool
      icon_of(entity_id) -> an MDI name or None (optional): the icon of a
        rule that names none is its entity's own at the moment it shows
      prepare_icon(entity_id) (optional): called for a rule's entity, so
        icon_of knows it later
    """

    def __init__(self, *, add: Callable[..., Any], remove: Callable[[str], Any],
                 get_state: Callable[[str], Any], track_states: Callable[..., Callable[[], None]],
                 call_later: Callable[..., Callable[[], None]],
                 register_ha: Callable[..., Callable[[], None]],
                 current_ha: Callable[[], dict], dismiss_ha: Callable[[str], Any],
                 may_watch: Callable[[str], bool],
                 icon_of: Callable[[str], Any] | None = None,
                 prepare_icon: Callable[[str], Any] | None = None) -> None:
        self._icon_of = icon_of
        self._prepare_icon = prepare_icon
        self._add = add
        self._remove = remove
        self._get_state = get_state
        self._track_states = track_states
        self._call_later = call_later
        self._register_ha = register_ha
        self._current_ha = current_ha
        self._dismiss_ha = dismiss_ha
        self._may_watch = may_watch
        self._ha_unsubscribe: Callable[[], None] | None = None
        # message id -> Home Assistant's notification id.
        self._ha_ids: dict[str, str] = {}
        self._expected = 0
        self._rules: dict[int, dict[str, Any]] = {}
        # Rules whose condition is met and counted: slot -> the rule's key.
        self._met: dict[int, tuple] = {}
        self._timers: dict[int, Callable[[], None]] = {}
        self._states_unsubscribe: Callable[[], None] | None = None
        self.refused: list[str] = []

    # The panel's requests ---------------------------------------------------

    def configure(self, ha: bool, rules: int) -> None:
        """What the panel asks for now; its "rule" requests follow."""
        self._expected = rules
        self.refused = []
        for index in [slot for slot in self._rules if slot >= rules]:
            self._forget_rule(index)
        self._set_ha(ha)
        self._track()

    def set_rule(self, rule: dict[str, Any]) -> bool:
        index = rule["n"]
        if index >= self._expected:
            return False
        if not self._may_watch(rule["entity"]):
            # Not an entity this panel may use: the rule never runs.
            self.refused.append(rule["entity"])
            self._forget_rule(index)
            self._track()
            return False
        known = self._rules.get(index)
        if known is not None and _rule_key(known) != _rule_key(rule):
            self._forget_rule(index)
        self._rules[index] = rule
        if not rule["icon"] and self._prepare_icon is not None:
            self._prepare_icon(rule["entity"])
        self._track()
        self._evaluate(index)
        return True

    def dismissed(self, message_id: str) -> None:
        """Somebody dismissed a message on the panel."""
        notification_id = self._ha_ids.pop(message_id, None)
        if notification_id is not None:
            self._dismiss_ha(notification_id)

    def stop(self) -> None:
        self._set_ha(False, keep_messages=True)
        for cancel in self._timers.values():
            cancel()
        self._timers = {}
        if self._states_unsubscribe is not None:
            self._states_unsubscribe()
            self._states_unsubscribe = None

    # Home Assistant's notifications ------------------------------------------

    def _set_ha(self, enabled: bool, keep_messages: bool = False) -> None:
        if enabled and self._ha_unsubscribe is None:
            self._ha_unsubscribe = self._register_ha(self._ha_changed)
            self._ha_changed("current", self._current_ha())
        elif not enabled and self._ha_unsubscribe is not None:
            self._ha_unsubscribe()
            self._ha_unsubscribe = None
            if not keep_messages:
                for message_id in list(self._ha_ids):
                    self._remove(message_id)
                self._ha_ids = {}

    def _ha_changed(self, update_type: Any, notifications: Any) -> None:
        kind = getattr(update_type, "value", update_type)
        if not isinstance(notifications, dict):
            return
        for notification_id, notification in notifications.items():
            message_id = panel_messages.ha_message_id(notification_id)
            if kind == _HA_GONE:
                if self._ha_ids.pop(message_id, None) is not None:
                    self._remove(message_id)
                continue
            if kind not in _HA_SHOWN or not isinstance(notification, dict):
                continue
            text = panel_messages.clean_text(notification.get("message"), notification.get("title"))
            # What is already on the panel is not announced again.
            if not text or (kind == "current" and message_id in self._ha_ids):
                continue
            self._ha_ids[message_id] = str(notification_id)
            self._add(text, message_id, None, None, panel_messages.SOURCE_HA, False)

    # Rules ---------------------------------------------------------------------

    def _forget_rule(self, index: int) -> None:
        cancel = self._timers.pop(index, None)
        if cancel is not None:
            cancel()
        self._rules.pop(index, None)
        if self._met.pop(index, None) is not None:
            self._remove(panel_messages.rule_message_id(index))

    def _track(self) -> None:
        if self._states_unsubscribe is not None:
            self._states_unsubscribe()
            self._states_unsubscribe = None
        entities = sorted({rule["entity"] for rule in self._rules.values()})
        if entities:
            self._states_unsubscribe = self._track_states(entities, self._state_changed)

    def _state_changed(self, entity_id: str) -> None:
        for index, rule in list(self._rules.items()):
            if rule["entity"] == entity_id:
                self._evaluate(index)

    def _evaluate(self, index: int) -> None:
        rule = self._rules.get(index)
        if rule is None:
            return
        met = panel_messages.rule_matches(rule, self._get_state(rule["entity"]))
        if not met:
            cancel = self._timers.pop(index, None)
            if cancel is not None:
                cancel()
            if self._met.pop(index, None) is not None:
                self._remove(panel_messages.rule_message_id(index))
            return
        # Met before and counted (shown, waiting or dismissed): nothing new.
        if self._met.get(index) == _rule_key(rule):
            return
        self._met[index] = _rule_key(rule)
        if rule["for"] > 0:
            self._timers[index] = self._call_later(rule["for"], lambda: self._fire(index))
        else:
            self._fire(index)

    def _fire(self, index: int) -> None:
        self._timers.pop(index, None)
        rule = self._rules.get(index)
        if rule is None or not panel_messages.rule_matches(rule, self._get_state(rule["entity"])):
            self._met.pop(index, None)
            return
        icon = rule["icon"]
        if not icon and self._icon_of is not None:
            # Automatic: the entity's own icon, as it is for this state.
            icon = panel_messages.clean_icon(self._icon_of(rule["entity"]))
        # "fill" is named only for a rule that asks for it.
        extra = {"fill": True} if rule.get("fill") and rule["color"] else {}
        self._add(rule["text"], panel_messages.rule_message_id(index), icon, rule["color"],
                  panel_messages.SOURCE_RULE, rule["quiet"], **extra)
