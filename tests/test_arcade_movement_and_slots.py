"""Check the same movement and slot rules as cartridges 034 and 026."""
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))
from arcade import game_034_pacman as maze
from arcade import game_026_space_invaders as fleet


class MovementAndSlotTests(unittest.TestCase):
    def test_patrol_leaves_each_start_without_crossing_walls(self):
        game = maze.Game034Pacman()
        game.init()
        game.start()
        self.assertEqual([(g.dir_x, g.dir_y) for g in game.ghosts], [(1, 0), (-1, 0), (0, 1)])
        with patch.object(maze, "random", random.Random(42)):
            for ghost in game.ghosts:
                start = ghost.x, ghost.y
                moved = False
                for _ in range(1800):
                    x, y = ghost.x, ghost.y
                    direction = ghost.dir_x, ghost.dir_y
                    game._move_ghost(ghost, 0.016667)
                    dx = abs(ghost.x - x)
                    if dx > 1:
                        self.assertEqual(ghost.y, 7)
                        dx = 16 - dx
                    distance = dx + abs(ghost.y - y)
                    if direction == (-ghost.dir_x, -ghost.dir_y):
                        # At a dead end the step retraces part of its path.
                        to_center = abs(x - round(x)) + abs(y - round(y))
                        distance = to_center + abs(ghost.x - round(x)) + abs(ghost.y - round(y))
                    self.assertAlmostEqual(distance, ghost.speed * 0.016667)
                    self.assertFalse(game._is_wall(round(ghost.x) % 16, round(ghost.y)))
                    moved |= abs(ghost.x - start[0]) + abs(ghost.y - start[1]) > 0.5
                self.assertTrue(moved)

    def test_collision_reset_and_tunnel_scoring(self):
        for index in range(3):
            game = maze.Game034Pacman()
            game.init()
            game.start()
            initial = [(g.x, g.y) for g in game.ghosts]
            game.ghosts[index].x, game.ghosts[index].y = game.pac_x, game.pac_y
            game.update(0.016667, 0, 0)
            self.assertEqual(game.lives, 2)
            self.assertEqual([(g.x, g.y) for g in game.ghosts], initial)
        game.pac_x, game.pac_y = 15.44, 7.0
        game.pac_dir_x = game.desired_dir_x = 1
        game.grid[7][0] = 1
        game.update(0.016667, 0, 0)
        self.assertEqual(game.grid[7][0], 1)
        game.update(0.016667, 0, 0)
        self.assertEqual(game.grid[7][0], 0)

    def test_action_buttons_start_and_restart(self):
        for key in (maze.KEY_A, maze.KEY_B):
            game = maze.Game034Pacman()
            game.init()
            game.update(0.016667, key, key)
            self.assertEqual(game.state, maze.STATE_PLAYING)
            game._state = maze.STATE_GAMEOVER
            game.update(0.016667, key, key)
            self.assertEqual(game.state, maze.STATE_GAMEOVER)
            game.state_timer = 0.51
            game.update(0.016667, key, key)
            self.assertEqual(game.state, maze.STATE_PLAYING)

    def test_tunnel_preserves_remaining_step(self):
        game = maze.Game034Pacman()
        game.init()
        game.start()
        ghost = game.ghosts[0]
        for x, direction in ((-0.49, -1), (15.49, 1)):
            ghost.x, ghost.y, ghost.dir_x, ghost.dir_y = x, 7, direction, 0
            game._move_ghost(ghost, 0.05)
            self.assertAlmostEqual(ghost.x, x + direction * (ghost.speed * 0.05 - 16))

    def test_shared_slots_and_repeat_fire(self):
        with patch.object(fleet, "random", random.Random(7)):
            for second, score in ((0, 10), (fleet.KEY_B, 30)):
                game = fleet.Game026SpaceInvaders()
                game.init()
                game.start()
                for step in range(1, 64):
                    key = {16: fleet.KEY_A, 31: second}.get(step, 0)
                    game.update(0.016667, key, key)
                self.assertEqual(game._score, score)
            game.bullets.clear()
            game._spawn_alien_bomb()
            for _ in range(4):
                game._fire_player_bullet()
            self.assertEqual(len(game.bullets), 4)
            game._spawn_alien_bomb()
            self.assertEqual(len(game.bullets), 4)
            self.assertGreater(game.bullets[0].vy, 0)
            game.bullets[0].active = False
            game._fire_player_bullet()
            self.assertTrue(all(b.active and b.vy < 0 for b in game.bullets))
