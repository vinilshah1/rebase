"""In-place UTF-16 editing. The sequencer holds exclusive access during apply."""

from dataclasses import dataclass

from sync.id_list import ElementId, IdList, IdListError, SavedRun
from sync.protocol import BOUNDS, SNAPSHOT_FORMAT, WireId, snapshot_from_storage, utf16_units


@dataclass(frozen=True)
class InsertPlan:
    known_index: int
    visible_index: int
    new_id: ElementId
    units: list[str]


@dataclass(frozen=True)
class DeletePlan:
    positions: list[tuple[int, int]]


type EditPlan = InsertPlan | DeletePlan


class RoomInvariantError(RuntimeError):
    pass


class DocumentLimitError(IdListError):
    pass


class RoomState:
    def __init__(self, seq: int, text_utf16: bytes, runs: object) -> None:
        if type(seq) is not int or not 0 <= seq <= BOUNDS["safeInteger"]:
            raise ValueError("Invalid room sequence")
        self.seq = seq
        self.ids = IdList.load(snapshot_from_storage(text_utf16, runs, SNAPSHOT_FORMAT))
        self.text = utf16_units(text_utf16)

    def snapshot(self) -> tuple[int, bytes, list[SavedRun]]:
        return self.seq, "".join(self.text).encode("utf-16-le", "surrogatepass"), self.ids.save()

    def prepare_insert(self, before: WireId | None, new: WireId, content: bytes) -> InsertPlan:
        units = utf16_units(content)
        if (
            len(self.text) + len(units) > BOUNDS["documentUnits"]
            or self.ids.known_length + len(units) > BOUNDS["knownIds"]
        ):
            raise DocumentLimitError("Document limit exceeded")
        anchor = ElementId(before["bunchId"], before["counter"]) if before is not None else None
        new_id = ElementId(new["bunchId"], new["counter"])
        return InsertPlan(
            self.ids.insertion_index(anchor, new_id, len(units)),
            self.ids.visible_index_after(anchor),
            new_id,
            units,
        )

    def prepare_delete(self, targets: list[WireId]) -> DeletePlan:
        positions = self.ids.deletion_positions(
            {(target["bunchId"], target["counter"]) for target in targets}
        )
        return DeletePlan(positions)

    def apply(self, plan: EditPlan) -> None:
        if isinstance(plan, InsertPlan):
            self.ids.insert_at(plan.known_index, plan.new_id, len(plan.units))
            self.text[plan.visible_index : plan.visible_index] = plan.units
        elif plan.positions:
            self.ids.mark_deleted(plan.positions)
            deleted = {visible for _, visible in plan.positions}
            destination = plan.positions[0][1]
            for source in range(destination, len(self.text)):
                if source not in deleted:
                    self.text[destination] = self.text[source]
                    destination += 1
            del self.text[destination:]
        if len(self.ids) != len(self.text):
            raise RoomInvariantError("I2: identity-list and UTF-16 text lengths disagree")
