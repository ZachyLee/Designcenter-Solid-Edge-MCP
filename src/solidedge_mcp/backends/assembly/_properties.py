"""Property operations for assembly components."""

import contextlib
import os
from typing import Any

from solidedge_mcp.backends import arrange, placement_undo
from solidedge_mcp.backends.errors import error_result

from ..constants import AssemblyRelationConstants
from ..logging import get_logger
from ._base import com_get

_logger = get_logger(__name__)


class PropertiesMixin:
    """Mixin providing component property modification methods."""

    def suppress_component(
        self, component_index: int, suppress: bool = True, component_name: str = ""
    ) -> dict[str, Any]:
        """Suppress a component by index, or bring a suppressed one back by name."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            placement_undo.need_together(doc)
            if not suppress:
                return arrange.unsuppress(doc, component_name)
            _, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err
            name = str(com_get(occurrence, "Name", ""))
            # Occurrence exposes no Suppress member (verified against
            # assembly.tlb): suppression goes through the document.
            doc.SetSuppressComponent(occurrence)
            return {
                "status": "updated",
                "component": component_index,
                "name": name,
                "suppressed": True,
                "note": (
                    "It is no longer in the list of components, and each component after it has "
                    "an index one lower. Bring it back with suppress false and this name."
                ),
            }
        except Exception as e:
            return error_result(e)

    def missing_files(self) -> dict[str, Any]:
        """Files the assembly cannot find, or takes from outside its folder."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return arrange.missing_files(doc)
        except Exception as e:
            return error_result(e)

    def set_component_visibility(self, component_index: int, visible: bool) -> dict[str, Any]:
        """
        Set the visibility of a component in the assembly.

        Args:
            component_index: 0-based index of the component
            visible: True to show, False to hide

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)
            occurrence.Visible = visible

            return {"status": "updated", "component_index": component_index, "visible": visible}
        except Exception as e:
            return error_result(e)

    def delete_component(self, component_index: int, component_name: str = "") -> dict[str, Any]:
        """
        Delete/remove a component from the assembly.

        Args:
            component_index: 0-based index of the component to remove
            component_name: Delete this pattern of components instead

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            if component_name:
                return arrange.delete_pattern(doc, component_name)

            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)
            name = com_get(occurrence, "Name", f"Component_{component_index}")
            count = occurrences.Count
            occurrence.Delete()
            if occurrences.Count == count:
                # No error comes for a copy that a pattern made: it just stays.
                patterns = doc.AssemblyPatterns
                names = [str(patterns.Item(at + 1).Name) for at in range(int(patterns.Count))]
                return {
                    "error": (
                        f"{name} was made by a pattern and stays. Delete the whole pattern: "
                        f"give its name as component_name. Patterns: {', '.join(names)}."
                    )
                }

            return {"status": "deleted", "component_index": component_index, "name": name}
        except Exception as e:
            return error_result(e)

    def ground_component(self, component_index: int, ground: bool = True) -> dict[str, Any]:
        """
        Ground (fix in place) or unground a component in the assembly.

        Args:
            component_index: 0-based index of the component
            ground: True to ground, False to unground

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            if ground:
                # Add a ground constraint
                relations = doc.Relations3d
                relations.AddGround(occurrence)
                return {"status": "grounded", "component_index": component_index}
            else:
                # Occurrence.Relations3d: the relations of this component only.
                relations = occurrence.Relations3d
                removed = 0
                for i in range(relations.Count, 0, -1):
                    if relations.Item(i).Type == AssemblyRelationConstants.igGroundRelation3d:
                        relations.Item(i).Delete()
                        removed += 1
                if removed:
                    return {"status": "ungrounded", "component_index": component_index}
                return {"error": "No ground relation found for this component"}
        except Exception as e:
            return error_result(e)

    def set_component_color(
        self, component_index: int, red: int, green: int, blue: int
    ) -> dict[str, Any]:
        """
        Set the color of a component in the assembly.

        Args:
            component_index: 0-based index of the component
            red: Red component (0-255)
            green: Green component (0-255)
            blue: Blue component (0-255)

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            red = max(0, min(255, red))
            green = max(0, min(255, green))
            blue = max(0, min(255, blue))

            # Occurrence has no SetColor, no Color, and no
            # UseOccurrenceColor/OccurrenceColor pair, so all three attempts
            # raised. FaceStyle is a get/put property, and a component is
            # coloured by handing it a style whose diffuse colour is wanted,
            # the same way a part body is.
            styles = com_get(doc, "FaceStyles")
            if styles is None:
                return {
                    "error": (
                        "This assembly has no FaceStyles collection, so a component "
                        "colour cannot be set."
                    )
                }

            name = f"MCP {red:02X}{green:02X}{blue:02X}"
            style = None
            with contextlib.suppress(Exception):
                style = styles.Item(name)
            if style is None:
                style = styles.Add(name, "")
            style.SetDiffuse(red / 255.0, green / 255.0, blue / 255.0)
            occurrence.FaceStyle = style

            return {
                "status": "updated",
                "component_index": component_index,
                "color": [red, green, blue],
                "hex": f"#{red:02x}{green:02x}{blue:02x}",
                "style": name,
            }
        except Exception as e:
            return error_result(e)

    def replace_component(
        self,
        component_index: int,
        new_file_path: str,
        replace_all: bool = False,
        paths: list[list[int]] | None = None,
    ) -> dict[str, Any]:
        """Replace components with another part or assembly file, in one step.

        Args:
            component_index: 0-based index of the component to replace.
            new_file_path: Path to the replacement file (.par or .asm).
            replace_all: Replace every copy of the same file, also inside subassemblies.
            paths: Replace these instead: 0-based indexes down the tree, one list per part.
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            if not os.path.exists(new_file_path):
                return {"error": f"File not found: {new_file_path}"}
            chosen = paths or [[component_index]]
            if replace_all:
                chosen = [each for path in chosen for each in arrange.copies(doc, path)]
            return arrange.swap(doc, chosen, new_file_path)
        except Exception as e:
            return error_result(e)

    def pattern_to_holes(self, component_index: int, holes_in: list[int]) -> dict[str, Any]:
        """Copy a component to the other holes like the one it stands in."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return arrange.to_holes(doc, component_index, holes_in)
        except Exception as e:
            return error_result(e)

    def pattern_along(self, component_index: int, target_index: int) -> dict[str, Any]:
        """Repeat a component wherever another component is repeated."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return arrange.along_with(doc, component_index, target_index)
        except Exception as e:
            return error_result(e)

    def explode_view(self, spacing: float = 0.0) -> dict[str, Any]:
        """Show the top-level components apart."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return arrange.explode(doc, spacing)
        except Exception as e:
            return error_result(e)

    def collapse_view(self) -> dict[str, Any]:
        """End the exploded view."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return arrange.collapse(doc)
        except Exception as e:
            return error_result(e)

    def is_tube(self, component_index: int) -> dict[str, Any]:
        """
        Check if a component occurrence is a tube.

        Reads occurrence.IsTube property.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with is_tube boolean
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            result: dict[str, Any] = {"component_index": component_index}

            try:
                result["is_tube"] = bool(occurrence.IsTube)
            except Exception:
                result["is_tube"] = False
                result["is_tube_note"] = "IsTube property not available on this occurrence"

            return result
        except Exception as e:
            return error_result(e)

    def get_adjustable_part(self, component_index: int) -> dict[str, Any]:
        """
        Get adjustable part info from a component occurrence.

        Reads occurrence.GetAdjustablePart() to check if the component
        is adjustable and retrieve its adjustable part object info.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with adjustable part info
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            result: dict[str, Any] = {"component_index": component_index}

            try:
                adj_part = occurrence.GetAdjustablePart()
                result["is_adjustable"] = adj_part is not None
                if adj_part is not None:
                    with contextlib.suppress(Exception):
                        result["adjustable_name"] = adj_part.Name
            except Exception:
                result["is_adjustable"] = False
                result["adjustable_note"] = "GetAdjustablePart not available on this occurrence"

            return result
        except Exception as e:
            return error_result(e)

    def make_writable(self, component_index: int) -> dict[str, Any]:
        """
        Make a component writable (editable) in the assembly.

        Uses occurrence.MakeWritable() to allow editing of the component.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            occurrence.MakeWritable()

            return {
                "status": "writable",
                "component_index": component_index,
            }
        except Exception as e:
            return error_result(e)

    def swap_family_member(
        self,
        component_index: int,
        new_member_name: str,
    ) -> dict[str, Any]:
        """
        Swap a Family of Parts occurrence for a different family member.

        Uses occurrence.SwapFamilyMember(newMemberName).

        Args:
            component_index: 0-based index of the component
            new_member_name: Name of the new family member

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            # SwapFamilyMember(MemberName as VT_BSTR,
            #     SwapAllOccurrences as VT_BOOL)
            occurrence.SwapFamilyMember(new_member_name, False)

            return {
                "status": "swapped",
                "component_index": component_index,
                "new_member_name": new_member_name,
            }
        except Exception as e:
            return error_result(e)
