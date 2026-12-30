"""
Integration tests for per-vertex color export (``export_vertex_colors``).
"""

import re
import unittest
import zipfile
import xml.etree.ElementTree as ET

import bpy

from io_mesh_3mf.api import export_3mf, import_3mf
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

    def test_ignored_in_paint_mode(self):
        self.add_cube("POINT")
        result = export_3mf(
            str(self.temp_file), export_vertex_colors=True, use_orca_format="PAINT", thumbnail_mode="NONE"
        )
        self.assertEqual(result.status, "FINISHED")
        with zipfile.ZipFile(self.temp_file) as archive:
            models = [archive.read(n) for n in archive.namelist() if n.endswith(".model")]
        self.assertNotIn(b"#FF0000FF", b"".join(models))

    def resources(self, root):
        return {r.get("id"): r for r in root.find("c:resources", NS)}

    def test_materials_and_vertex_colors_are_both_stored(self):
        cube = self.add_cube("CORNER")
        cube.data.materials.append(self.create_red_material())
        cube.data.materials.append(self.create_blue_material())
        cube.data.polygons[0].material_index = 1
        root = self.export(export_vertex_colors=True)

        resources = self.resources(root)
        materials = root.find("c:resources/c:basematerials", NS)
        names = [base.get("name") for base in materials]
        attribute = cube.data.color_attributes.active_color
        cube.data.calc_loop_triangles()
        triangles = self.mesh_objects(root)[0].findall(".//c:triangle", NS)
        self.assertEqual(len(triangles), len(cube.data.loop_triangles))

        for source, written in zip(cube.data.loop_triangles, triangles):
            layers = resources[written.get("pid")]
            material_id, colors_id = layers.get("pids").split()
            self.assertEqual(material_id, materials.get("id"))
            multis = layers.findall("m:multi", NS)
            for loop, key in zip(source.loops, ("p1", "p2", "p3")):
                material, color = map(int, multis[int(written.get(key))].get("pindices").split())
                self.assertEqual(names[material], cube.data.materials[source.material_index].name)
                expected = "#%02X%02X%02X%02X" % tuple(
                    round(channel * 255) for channel in attribute.data[loop].color_srgb
                )
                self.assertEqual(resources[colors_id][color].get("color"), expected)

    def test_reimport_keeps_materials(self):
        cube = self.add_cube("POINT")
        for name, color in (("First", (0.8, 0.8, 0.8, 1.0)), ("Second", (0.0, 0.0, 0.8, 1.0))):
            material = bpy.data.materials.new(name)
            # Distinct colors, or the importer reuses one material for both.
            material.use_nodes = True
            material.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = color
            cube.data.materials.append(material)
        for polygon in cube.data.polygons:
            polygon.material_index = polygon.index % 2
        names = [cube.data.materials[p.material_index].name for p in cube.data.polygons]
        self.export(export_vertex_colors=True)

        bpy.data.batch_remove(list(bpy.data.objects) + list(bpy.data.materials))
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH").data
        imported = [mesh.materials[p.material_index].name for p in mesh.polygons]
        # The importer triangulates the six quads.
        self.assertEqual(sorted(imported), sorted(names * 2))

    def round_trip(self):
        """Export, clear the data, import and return the imported mesh."""
        self.export(export_vertex_colors=True)
        bpy.data.batch_remove(list(bpy.data.objects) + list(bpy.data.meshes) + list(bpy.data.materials))
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        return next(o for o in bpy.context.scene.objects if o.type == "MESH")

    def corner_values(self, obj):
        """Sorted (position, color) of every triangle corner; export moves models to the bed."""
        bpy.context.view_layer.update()
        mesh = obj.data
        mesh.calc_loop_triangles()
        attribute = mesh.color_attributes.active_color
        points = [obj.matrix_world @ vertex.co for vertex in mesh.vertices]
        lowest = [min(point[axis] for point in points) for axis in range(3)]
        values = []
        for triangle in mesh.loop_triangles:
            for vertex, loop in zip(triangle.vertices, triangle.loops):
                element = attribute.data[vertex if attribute.domain == "POINT" else loop]
                position = tuple(round(v - low, 4) for v, low in zip(points[vertex], lowest))
                values.append((position, tuple(round(c * 255) for c in element.color_srgb)))
        return sorted(values)

    def assert_restored(self, domain, data_type):
        cube = self.add_cube(domain, data_type)
        expected = self.corner_values(cube)
        imported = self.round_trip()
        mesh = imported.data
        warnings = [w for w in import_3mf(str(self.temp_file)).warnings if "is missing" in w]
        self.assertEqual(warnings, [])
        attribute = mesh.color_attributes.active_color
        self.assertEqual((attribute.name, attribute.domain, attribute.data_type), ("Col", domain, data_type))
        self.assertEqual(self.corner_values(imported), expected)
        self.assertEqual(len(mesh.materials), 0)
        self.assertNotIn("3mf_colorgroups", bpy.context.scene)

    def test_reimport_restores_point_colors(self):
        self.assert_restored("POINT", "FLOAT_COLOR")

    def test_reimport_restores_corner_colors(self):
        self.assert_restored("CORNER", "BYTE_COLOR")

    def test_reimport_restores_colors_with_materials(self):
        cube = self.add_cube("POINT")
        cube.data.materials.append(bpy.data.materials.new("Kept"))
        expected = self.corner_values(cube)
        imported = self.round_trip()
        mesh = imported.data
        self.assertEqual(self.corner_values(imported), expected)
        self.assertEqual([m.name for m in mesh.materials], ["Kept"])
        self.assertNotIn("3mf_passthrough_pid", mesh)

        # A second export must not carry the first one's color resources along.
        root = self.export(export_vertex_colors=True)
        self.assertEqual(len(root.findall("c:resources/m:colorgroup", NS)), 1)
        self.assertEqual(len(root.findall("c:resources/m:multiproperties", NS)), 1)

    def import_colors(self, mode, tagged):
        """Import an exported cube, optionally untagged as another program would write it."""
        self.add_cube("POINT", "FLOAT_COLOR")
        self.export(export_vertex_colors=True)
        if not tagged:
            with zipfile.ZipFile(self.temp_file) as archive:
                files = {name: archive.read(name) for name in archive.namelist()}
            model = files["3D/3dmodel.model"].decode()
            model, count = re.subn(r' [\w]+:(attribute|domain|type)="[^"]*"', "", model)
            self.assertEqual(count, 3)
            files["3D/3dmodel.model"] = model.encode()
            with zipfile.ZipFile(self.temp_file, "w") as archive:
                for name, data in files.items():
                    archive.writestr(name, data)
        bpy.data.batch_remove(list(bpy.data.objects) + list(bpy.data.meshes) + list(bpy.data.materials))
        import_3mf(str(self.temp_file), color_groups=mode)
        mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH").data
        attributes = [(a.name, a.domain, a.data_type) for a in mesh.color_attributes]
        return attributes, len(mesh.materials)

    def test_color_groups_modes(self):
        tagged = [("Col", "POINT", "FLOAT_COLOR")]
        plain = [("Color", "CORNER", "BYTE_COLOR")]
        for mode, is_tagged, attributes, materials in (
            ("AUTO", True, tagged, 0),
            ("AUTO", False, [], 2),
            ("VERTEX_COLORS", True, tagged, 0),
            ("VERTEX_COLORS", False, plain, 0),
            ("MATERIALS", True, [], 2),
            ("MATERIALS", False, [], 2),
        ):
            with self.subTest(mode=mode, tagged=is_tagged):
                bpy.data.batch_remove(list(bpy.data.objects) + list(bpy.data.meshes))
                self.assertEqual(self.import_colors(mode, is_tagged), (attributes, materials))

    def test_textured_material_keeps_texture_coordinates(self):
        cube = self.add_cube("POINT")
        material = self.create_red_material()
        image = bpy.data.images.new("checker", 4, 4)
        image.pack()
        node = material.node_tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        material.node_tree.links.new(
            node.outputs["Color"], material.node_tree.nodes["Principled BSDF"].inputs["Base Color"]
        )
        cube.data.materials.append(material)
        root = self.export(export_vertex_colors=True)

        resources = self.resources(root)
        for triangle in self.mesh_objects(root)[0].findall(".//c:triangle", NS):
            layers = resources[triangle.get("pid")]
            tags = [resources[i].tag.split("}")[1] for i in layers.get("pids").split()]
            self.assertEqual(tags, ["texture2dgroup", "colorgroup"])

    def test_faces_without_material_use_colorgroup(self):
        cube = self.add_cube("POINT")
        self.assert_corner_colors(self.export(export_vertex_colors=True), cube)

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
