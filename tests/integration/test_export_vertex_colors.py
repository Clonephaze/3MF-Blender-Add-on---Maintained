"""
Integration tests for per-vertex color export (``export_vertex_colors``).
"""

import unittest
import zipfile
import xml.etree.ElementTree as ET

import bpy

from io_mesh_3mf.api import export_3mf
from test_base import Blender3mfTestCase

NS = {
    "c": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02",
    "m": "http://schemas.microsoft.com/3dmanufacturing/material/2015/02",
}
RED = (1.0, 0.0, 0.0, 1.0)
GREEN = (0.0, 1.0, 0.0, 1.0)


class VertexColorExportTests(Blender3mfTestCase):
    """Per-vertex colors written as ``<m:colorgroup>`` resources."""

    def add_cube(self, domain=None, data_type="FLOAT_COLOR"):
        """Add a cube, optionally with alternating red and green colors."""
        bpy.ops.mesh.primitive_cube_add()
        cube = bpy.context.object
        if domain:
            attribute = cube.data.color_attributes.new("Col", data_type, domain)
            for i, element in enumerate(attribute.data):
                element.color_srgb = RED if i % 2 else GREEN
            cube.data.color_attributes.active_color = attribute
        return cube

    def export(self, **kwargs):
        """Export the scene and return the parsed model XML."""
        result = export_3mf(str(self.temp_file), thumbnail_mode="NONE", **kwargs)
        self.assertEqual(result.status, "FINISHED")
        with zipfile.ZipFile(self.temp_file) as archive:
            return ET.fromstring(archive.read("3D/3dmodel.model"))

    def mesh_objects(self, root):
        return [o for o in root.findall("c:resources/c:object", NS) if o.find("c:mesh", NS) is not None]

    def assert_corner_colors(self, root, cube):
        """Every triangle corner must reference the color of its source element."""
        attribute = cube.data.color_attributes.active_color
        model_object = self.mesh_objects(root)[0]
        group = root.find(f"c:resources/m:colorgroup[@id='{model_object.get('pid')}']", NS)
        colors = [color.get("color") for color in group]
        triangles = model_object.findall(".//c:triangle", NS)

        cube.data.calc_loop_triangles()
        self.assertEqual(len(triangles), len(cube.data.loop_triangles))
        for source, written in zip(cube.data.loop_triangles, triangles):
            elements = source.vertices if attribute.domain == "POINT" else source.loops
            self.assertEqual(written.get("pid"), group.get("id"))
            for element, key in zip(elements, ("p1", "p2", "p3")):
                expected = "#%02X%02X%02X%02X" % tuple(
                    round(channel * 255) for channel in attribute.data[element].color_srgb
                )
                self.assertEqual(colors[int(written.get(key))], expected)

    def test_point_domain(self):
        cube = self.add_cube("POINT")
        self.assert_corner_colors(self.export(export_vertex_colors=True), cube)

    def test_corner_domain_byte_color(self):
        cube = self.add_cube("CORNER", "BYTE_COLOR")
        self.assert_corner_colors(self.export(export_vertex_colors=True), cube)

    def test_disabled_by_default(self):
        self.add_cube("POINT")
        root = self.export(use_orca_format="STANDARD")
        self.assertEqual(root.findall("c:resources/m:colorgroup", NS), [])

    def test_overrides_paint_mode(self):
        cube = self.add_cube("POINT")
        self.assert_corner_colors(self.export(export_vertex_colors=True, use_orca_format="PAINT"), cube)

    def test_object_without_colors_keeps_material(self):
        cube = self.add_cube()
        cube.data.materials.append(self.create_red_material())
        root = self.export(export_vertex_colors=True)
        self.assertEqual(root.findall("c:resources/m:colorgroup", NS), [])
        group = root.find("c:resources/c:basematerials", NS)
        self.assertEqual(self.mesh_objects(root)[0].get("pid"), group.get("id"))

    def test_linked_duplicates_share_colorgroup(self):
        cube = self.add_cube("POINT")
        duplicate = cube.copy()
        duplicate.location.x = 3
        bpy.context.collection.objects.link(duplicate)
        root = self.export(export_vertex_colors=True)
        self.assertEqual(len(root.findall("c:resources/m:colorgroup", NS)), 1)
        self.assert_corner_colors(root, cube)

    def test_colorgroup_defined_before_use(self):
        parent = self.add_cube("POINT")
        child = self.add_cube("CORNER")
        child.parent = parent
        root = self.export(export_vertex_colors=True)
        defined = set()
        for resource in root.find("c:resources", NS):
            if resource.get("pid"):
                self.assertIn(resource.get("pid"), defined)
            defined.add(resource.get("id"))

    def test_operator_property(self):
        self.add_cube("POINT")
        result = bpy.ops.export_mesh.threemf(
            filepath=str(self.temp_file), export_vertex_colors=True, thumbnail_mode="NONE"
        )
        self.assertEqual(result, {"FINISHED"})
        with zipfile.ZipFile(self.temp_file) as archive:
            root = ET.fromstring(archive.read("3D/3dmodel.model"))
        self.assertEqual(len(root.findall("c:resources/m:colorgroup", NS)), 1)


if __name__ == "__main__":
    unittest.main()
