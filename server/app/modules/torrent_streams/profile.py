from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class PreferenceRank:
    """Egy felhasználói preferencia rangsora: attribútum-azonosító → hely (kisebb az előbbre való)."""

    preference_id: str
    ranks: Mapping[str, int]
    fallback: int


@dataclass(frozen=True, slots=True)
class StreamProfile:
    """A streamlista minden adatbázisból származó bemenete, egyszer beolvasva.

    A kérés Sessionjéből készül, még a kérés élete alatt. A megosztott (Singleflight)
    streamlekérés csak ezt kapja, ORM-objektumot és Sessiont nem: a kezdeményező kérés
    megszakadása és lezárása után is használható, és a csatlakozó kérések sem függenek
    egy már lezárt Sessiontől.
    """

    user_id: str
    api_key: str
    app_url: str
    torrent_seed: int | None
    enable_smart_filter: bool
    smart_filter_limit: int
    smart_filter_grouping_preference_id: str | None
    enable_stream_deduplication: bool
    enable_downloaded_marker: bool
    enable_fallback_subtitles: bool
    excluded_attribute_ids: frozenset[str]
    # A felhasználó sorrendje szerint rendezve
    preference_ranks: tuple[PreferenceRank, ...]
    # Preferencia-azonosító → beállítás, a kizárásvizsgálathoz
    preference_multiple: Mapping[str, bool]
    preference_strict_exclusion: Mapping[str, bool]

    @classmethod
    def from_user(cls, user: Any, *, app_url: str, preferences: Iterable[Any]) -> "StreamProfile":
        """Pillanatkép egy már betöltött kapcsolatú felhasználóból és a preferencialistából.

        Az alapértékek a korábbi ``getattr``-os olvasásokéval egyeznek.
        """
        preference_ranks: list[PreferenceRank] = []
        for user_preference in sorted(user.preference_definitions, key=lambda preference: preference.order):
            definition_attributes = sorted(
                user_preference.definition.definition_attributes,
                key=lambda def_attr: def_attr.order,
            )
            preference_ranks.append(
                PreferenceRank(
                    preference_id=user_preference.definition.preference_id,
                    ranks={def_attr.attribute_id: idx for idx, def_attr in enumerate(definition_attributes)},
                    fallback=len(definition_attributes),
                )
            )

        preferences = list(preferences)
        return cls(
            user_id=user.id,
            api_key=user.api_key,
            app_url=app_url,
            torrent_seed=getattr(user, "torrent_seed", None),
            enable_smart_filter=bool(user.enable_smart_filter),
            smart_filter_limit=user.smart_filter_limit,
            smart_filter_grouping_preference_id=getattr(user, "smart_filter_grouping_preference_id", None),
            enable_stream_deduplication=bool(getattr(user, "enable_stream_deduplication", True)),
            enable_downloaded_marker=bool(getattr(user, "enable_downloaded_marker", True)),
            enable_fallback_subtitles=bool(getattr(user, "enable_fallback_subtitles", False)),
            excluded_attribute_ids=frozenset(exclusion.attribute_id for exclusion in user.attribute_exclusions),
            preference_ranks=tuple(preference_ranks),
            preference_multiple={preference.id: preference.multiple for preference in preferences},
            preference_strict_exclusion={
                preference.id: preference.strict_exclusion for preference in preferences
            },
        )
