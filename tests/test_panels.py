"""Rounded panel corner maths (anti-aliased corners without third-party packages)."""

import unittest

from panels import (
    PANEL_BORDER_W,
    PANEL_RADIUS,
    SUB_PANEL_BORDER_W,
    SUB_PANEL_RADIUS,
    corner_coverage,
    corner_pixel_colors,
)


class CornerCoverageTests(unittest.TestCase):
    def test_grid_size_matches_radius(self) -> None:
        grid = corner_coverage(8, 2)
        self.assertEqual(len(grid), 8)
        self.assertTrue(all(len(row) == 8 for row in grid))

    def test_outer_corner_pixel_is_outside(self) -> None:
        f_fill, f_border = corner_coverage(8, 2)[0][0]
        self.assertEqual((f_fill, f_border), (0.0, 0.0))

    def test_inner_corner_pixel_is_fill(self) -> None:
        f_fill, f_border = corner_coverage(8, 2)[7][7]
        self.assertEqual(f_fill, 1.0)
        self.assertEqual(f_border, 0.0)

    def test_edge_pixels_carry_border(self) -> None:
        # Pixels next to the straight edges (row 0 at the arc end) are mostly border.
        _fill, border = corner_coverage(8, 2)[0][7]
        self.assertGreater(border, 0.5)

    def test_fractions_never_exceed_one(self) -> None:
        for r, w in ((8, 2), (6, 1), (4, 1)):
            for row in corner_coverage(r, w):
                for f_fill, f_border in row:
                    self.assertLessEqual(f_fill + f_border, 1.0 + 1e-9)

    def test_corner_is_symmetric(self) -> None:
        grid = corner_coverage(8, 2)
        for i in range(8):
            for j in range(8):
                self.assertAlmostEqual(grid[i][j][0], grid[j][i][0])
                self.assertAlmostEqual(grid[i][j][1], grid[j][i][1])

    def test_pixel_colors_blend_between_known_colors(self) -> None:
        grid = corner_pixel_colors(8, 2, "#ffffff", "#ff0000", "#000000")
        self.assertEqual(grid[0][0], "#000000")
        self.assertEqual(grid[7][7], "#ffffff")

    def test_constants_match_rust(self) -> None:
        self.assertEqual((PANEL_RADIUS, PANEL_BORDER_W), (8, 2))
        self.assertEqual((SUB_PANEL_RADIUS, SUB_PANEL_BORDER_W), (6, 1))


if __name__ == "__main__":
    unittest.main()
