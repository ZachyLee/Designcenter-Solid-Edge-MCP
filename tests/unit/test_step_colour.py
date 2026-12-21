"""The colour of a part read from its STEP copy: a SolidWorks part has no style the API gives."""

from solidedge_mcp.backends.export._step_colour import step_colour


def _style(first: int, rgb: str, item: int, kind: str = "STYLED_ITEM") -> str:
    """The chain Solid Edge-like exporters write, from the colour up to the styled item."""
    return f"""
#{first}=COLOUR_RGB('',{rgb});
#{first + 1}=FILL_AREA_STYLE_COLOUR('',#{first});
#{first + 2}=FILL_AREA_STYLE('',(#{first + 1}));
#{first + 3}=SURFACE_STYLE_FILL_AREA(#{first + 2});
#{first + 4}=SURFACE_SIDE_STYLE('',(#{first + 3}));
#{first + 5}=SURFACE_STYLE_USAGE(.BOTH.,#{first + 4});
#{first + 6}=PRESENTATION_STYLE_ASSIGNMENT((#{first + 5}));
#{first + 7}={kind}('',(#{first + 6}),#{item}{",#999" if kind.startswith("OVER") else ""});
"""


FACES = "".join(f"#{n}=ADVANCED_FACE('',(#500),#600,.T.);\n" for n in range(1, 7))
SOLID = "#10=MANIFOLD_SOLID_BREP('',#11);\n#11=CLOSED_SHELL('',(#1,#2,#3,#4,#5,#6));\n"


def test_one_colour_on_the_solid():
    text = "ISO-10303-21;\nDATA;\n" + FACES + SOLID + _style(100, "0.639,0.667,0.686", 10)
    assert step_colour(text) == [0.639, 0.667, 0.686]


def test_the_colour_on_most_faces_wins_over_the_solid_colour():
    # The solid is blue-grey, four of its six faces are orange.
    text = FACES + SOLID + _style(100, "0.467,0.467,0.733", 10)
    text += "".join(
        _style(200 + 10 * n, "1.,0.502,0.251", n, "OVER_RIDING_STYLED_ITEM") for n in range(1, 5)
    )
    assert step_colour(text) == [1.0, 0.502, 0.251]


def test_the_solid_colour_wins_when_it_covers_more_faces():
    text = FACES + SOLID + _style(100, "0.467,0.467,0.733", 10) + _style(200, "1.,0.502,0.251", 1)
    assert step_colour(text) == [0.467, 0.467, 0.733]


def test_entities_over_several_lines_and_with_spaces():
    text = (
        FACES
        + SOLID
        + _style(100, "0.5, 0.25,\n 1.0", 10).replace("=", " = ").replace("(#", "(\n #")
    )
    assert step_colour(text) == [0.5, 0.25, 1.0]


def test_a_colour_no_styled_item_uses_is_not_the_parts_colour():
    assert step_colour(FACES + SOLID + "#100=COLOUR_RGB('',1.,0.,0.);\n") is None


def test_no_colour_at_all_and_text_that_is_not_step():
    assert step_colour(FACES + SOLID) is None
    assert step_colour("\x00\x01 not a STEP file") is None
    assert step_colour("") is None


def test_a_file_with_no_face_entities_still_gives_the_solid_colour():
    assert step_colour(SOLID + _style(100, "0.2,0.4,0.6", 10)) == [0.2, 0.4, 0.6]


def test_the_shapes_solid_edge_2026_wrote_for_the_solidworks_sample():
    """Laptop probe, 20 Dec 2026: the cylinder (orange on screen) and the thomson shaft."""
    faces = "".join(f"#{n}=ADVANCED_FACE('',(#5000),#6000,.T.);\n" for n in range(1, 41))
    solid = "#75=BREP_WITH_VOIDS('',#76,(#77));\n"
    # The over-riding items come before the solid's own styled item in the file.
    text = "FILE_SCHEMA (('AUTOMOTIVE_DESIGN {1 0 10303 214 3 1 1}'));\n" + faces + solid
    for n in range(1, 41):
        rgb = "1.,0.467,0.2" if n <= 36 else "0.467,0.467,0.733"
        text += _style(1000 + 10 * n, rgb, n, "OVER_RIDING_STYLED_ITEM")
    text += _style(100, "1.,0.502,0.251", 75)
    assert step_colour(text) == [1.0, 0.467, 0.2]

    shaft = "".join(f"#{n}=ADVANCED_FACE('',(#5000),#6000,.T.);\n" for n in range(1, 4))
    shaft += "#75=MANIFOLD_SOLID_BREP('',#76);\n"
    shaft += "".join(
        _style(1000 + 10 * n, "0.6,0.667,0.667", n, "OVER_RIDING_STYLED_ITEM") for n in range(1, 4)
    )
    shaft += _style(100, "0.639,0.667,0.686", 75)
    assert step_colour(shaft) == [0.6, 0.667, 0.667]


def test_an_over_riding_item_counts_for_its_item_even_when_that_is_no_face_entity():
    # Not checked on the laptop that the item is an ADVANCED_FACE: it must not pass for the solid.
    text = (
        SOLID
        + "#700=OPEN_SHELL('',(#1));\n"
        + _style(200, "1.,0.,0.", 700, "OVER_RIDING_STYLED_ITEM")
    )
    text += _style(100, "0.,0.,1.", 10)
    assert step_colour(FACES + text) == [0.0, 0.0, 1.0]
