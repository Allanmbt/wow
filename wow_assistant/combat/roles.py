"""角色专属的战斗规则与 Q 校验。"""

from dataclasses import dataclass
from pathlib import Path

from ..paths import asset_path
from .skills import ATTACK_SKILLS, PVE_SKILLS, TEMPLATE


@dataclass(frozen=True)
class CombatRole:
    key: str
    label: str
    seal_region_key: str
    seal_template: Path
    q_required: bool
    sanction: bool
    seal_dance: bool
    mana_seal: bool
    rotation: tuple[tuple[str, ...], ...] = ()

    @property
    def attack_skills(self):
        skills = {key: skill for key, skill in ATTACK_SKILLS.items() if key != "sanction" or self.sanction}
        if self.rotation:
            skills.update(PVE_SKILLS)
        return skills

    def skill_config_key(self, key):
        return "pve_hammer" if self.rotation and key == "hammer" else key


PVP = CombatRole("pvp", "PvP 惩戒", "seal_region", TEMPLATE, q_required=True,
                 sanction=True, seal_dance=True, mana_seal=True)
PVE = CombatRole("pve", "PvE 防骑", "pve_seal_region", asset_path("pve_seal_ready.png"),
                 q_required=False, sanction=False, seal_dance=False, mana_seal=False,
                 rotation=(("seal",), ("holy_shield",), ("consecration",), ("strike", "judgment")))
ROLES = {role.key: role for role in (PVP, PVE)}
