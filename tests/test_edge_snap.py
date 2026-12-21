"""Edge snap + auto-hide peek geometry (shared rule with rust/src/main.rs)."""

import unittest

from status_logic import (
    DOCK_SNAP_PX,
    PEEK_STRIP_PX,
    dock_edge_for,
    docked_position,
    peek_geometry,
)

# 1920 x 1080 monitor with a 48 px taskbar at the bottom
WORK = (0, 0, 1920, 1032)
W, H = 396, 600


class DockEdgeTests(unittest.TestCase):
    def test_constants_match_rust(self) -> None:
        self.assertEqual((DOCK_SNAP_PX, PEEK_STRIP_PX), (24, 14))

    def test_no_edge_in_the_middle(self) -> None:
        self.assertIsNone(dock_edge_for(700, 200, W, H, WORK))

    def test_left_and_right(self) -> None:
        self.assertEqual(dock_edge_for(10, 200, W, H, WORK), "left")
        self.assertEqual(dock_edge_for(1920 - W - 20, 200, W, H, WORK), "right")

    def test_top_and_bottom(self) -> None:
        self.assertEqual(dock_edge_for(700, 15, W, H, WORK), "top")
        self.assertEqual(dock_edge_for(700, 1032 - H - 5, W, H, WORK), "bottom")

    def test_just_outside_threshold(self) -> None:
        self.assertIsNone(dock_edge_for(700, DOCK_SNAP_PX + 1, W, H, WORK))

    def test_corner_picks_the_nearest_edge(self) -> None:
        self.assertEqual(dock_edge_for(20, 4, W, H, WORK), "top")
        self.assertEqual(dock_edge_for(3, 18, W, H, WORK), "left")

    def test_corner_tie_prefers_left_right(self) -> None:
        self.assertEqual(dock_edge_for(10, 10, W, H, WORK), "left")

    def test_bottom_uses_work_area_not_monitor(self) -> None:
        # Flush with the monitor bottom (1080), over the 48 px taskbar: not "bottom".
        self.assertIsNone(dock_edge_for(700, 1080 - H, W, H, WORK))


class DockGeometryTests(unittest.TestCase):
    def test_docked_positions(self) -> None:
        self.assertEqual(docked_position("left", 9, 200, W, H, WORK), (0, 200))
        self.assertEqual(docked_position("right", 1500, 200, W, H, WORK), (1920 - W, 200))
        self.assertEqual(docked_position("top", 700, 12, W, H, WORK), (700, 0))
        self.assertEqual(docked_position("bottom", 700, 420, W, H, WORK), (700, 1032 - H))

    def test_side_peek_slides_off_screen(self) -> None:
        self.assertEqual(peek_geometry("left", 0, 200, W, H, WORK), (14 - W, 200, W, H))
        self.assertEqual(peek_geometry("right", 1524, 200, W, H, WORK), (1920 - 14, 200, W, H))

    def test_top_bottom_peek_collapse_to_a_strip(self) -> None:
        self.assertEqual(peek_geometry("top", 700, 0, W, H, WORK), (700, 0, W, 14))
        # Bottom strip sits just above the taskbar (work-area bottom 1032)
        self.assertEqual(peek_geometry("bottom", 700, 432, W, H, WORK), (700, 1032 - 14, W, 14))

    def test_multi_monitor_offsets(self) -> None:
        work = (1920, 0, 3840, 1040)  # second monitor to the right
        self.assertEqual(dock_edge_for(1930, 500, W, H, work), "left")
        self.assertEqual(peek_geometry("bottom", 2500, 440, W, H, work), (2500, 1026, W, 14))


if __name__ == "__main__":
    unittest.main()
