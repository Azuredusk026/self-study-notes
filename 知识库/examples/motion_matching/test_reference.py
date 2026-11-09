import math
import unittest
from reference import (Interaction, catmull_phase, contact_local, decay_offset,
                       distance_time, feature_cost, feature_statistics, rbf_weights, search)


class MotionReferenceTests(unittest.TestCase):
    def test_statistics(self):
        means, scales = feature_statistics([[0, 2], [2, 2]])
        self.assertEqual(means, [1, 2])
        self.assertEqual(scales, [1, 1e-6])

    def test_empty_statistics(self):
        with self.assertRaises(ValueError):
            feature_statistics([])

    def test_rectangular_statistics(self):
        with self.assertRaises(ValueError):
            feature_statistics([[1], [1, 2]])

    def test_cost_components(self):
        total, parts = feature_cost([0, 0], [1, 2], [1, 2], [2, 3])
        self.assertEqual(parts, [2, 3])
        self.assertEqual(total, 5)

    def test_units_invariant(self):
        first = feature_cost([0.2], [0.8], [0.3], [2])[0]
        second = feature_cost([20], [80], [30], [2])[0]
        self.assertAlmostEqual(first, second)

    def test_invalid_cost(self):
        with self.assertRaises(ValueError):
            feature_cost([0], [1], [0], [1])

    def test_search_filters(self):
        candidates = [dict(id=1, features=[0], tags=set(), valid=True),
                      dict(id=2, features=[2], tags={"door"}, valid=True)]
        self.assertEqual(search([0], candidates, [1], [1], {"door"})[1], 2)

    def test_search_empty(self):
        self.assertIsNone(search([0], [], [1], [1]))

    def test_search_tie(self):
        candidates = [dict(id=index, features=[1], tags=set(), valid=True) for index in [3, 1]]
        self.assertEqual(search([0], candidates, [1], [1])[1], 1)

    def test_continuity_penalty(self):
        candidates = [dict(id=1, features=[0.2], tags=set(), valid=True),
                      dict(id=2, features=[0], tags=set(), valid=True)]
        self.assertEqual(search([0], candidates, [1], [1], continuing_id=1, switch_penalty=0.1)[1], 1)

    def test_curve_interpolation(self):
        self.assertAlmostEqual(distance_time([0, 0.5, 1], [0, 0.2, 1], 0.6), 0.75)

    def test_curve_clamp(self):
        self.assertEqual(distance_time([0, 1], [0, 1], 2), 1)

    def test_curve_plateau(self):
        self.assertEqual(distance_time([0, 1, 2, 3], [0, 1, 1, 2], 1), 1)
        self.assertAlmostEqual(distance_time([0, 1, 2, 3], [0, 1, 1, 2], 1.5), 2.5)

    def test_curve_single(self):
        self.assertEqual(distance_time([1], [0], 0.5), 1)

    def test_curve_nonmonotone(self):
        with self.assertRaises(ValueError):
            distance_time([0, 1, 2], [0, 2, 1], 1)

    def test_decay_initial(self):
        self.assertEqual(decay_offset(1, 2, 4, 0), (1, 2))

    def test_decay_partition(self):
        direct = decay_offset(1, -0.4, 6, 0.3)
        first = decay_offset(1, -0.4, 6, 0.1)
        split = decay_offset(*first, 6, 0.2)
        self.assertAlmostEqual(direct[0], split[0])
        self.assertAlmostEqual(direct[1], split[1])

    def test_decay_convergence(self):
        offset, velocity = decay_offset(1, 0, 10, 5)
        self.assertLess(abs(offset) + abs(velocity), 1e-15)

    def test_decay_invalid(self):
        with self.assertRaises(ValueError):
            decay_offset(1, 0, 1, -1)

    def test_decay_retarget_continuity(self):
        old_output, old_velocity, new_target, new_velocity = 2, 3, -1, 1
        offset, velocity = decay_offset(old_output - new_target, old_velocity - new_velocity, 5, 0)
        self.assertEqual(new_target + offset, old_output)
        self.assertEqual(new_velocity + velocity, old_velocity)

    def test_contact_coordinates(self):
        self.assertEqual(contact_local((2, 0), (1, 0), 0), (1, 0))

    def test_contact_rotation(self):
        local = contact_local((0, 2), (0, 1), math.pi / 2)
        self.assertAlmostEqual(local[0], 1)
        self.assertAlmostEqual(local[1], 0)

    def test_phase_periodic(self):
        self.assertAlmostEqual(catmull_phase([0, 1, 0, -1], 0.3),
                               catmull_phase([0, 1, 0, -1], 0.3 + 2 * math.pi))

    def test_phase_knots(self):
        self.assertAlmostEqual(catmull_phase([0, 1, 0, -1], math.pi / 2), 1)

    def test_phase_seam(self):
        epsilon = 1e-6
        self.assertLess(abs(catmull_phase([0, 1, 0, -1], epsilon)
                            - catmull_phase([0, 1, 0, -1], 2 * math.pi - epsilon)), 1e-5)

    def test_interaction_flow(self):
        state = Interaction()
        session = state.prepare(3)
        self.assertTrue(state.arrive(session, 3, 0.01, 0.02))
        self.assertEqual(state.motion_owner, "contact")
        self.assertTrue(state.finish(session))
        self.assertEqual(state.motion_owner, "player")

    def test_interaction_stale(self):
        state = Interaction()
        stale = state.prepare(3)
        state.cancel()
        state.prepare(3)
        self.assertFalse(state.arrive(stale, 3, 0, 0.02))

    def test_interaction_object_changed(self):
        state = Interaction()
        session = state.prepare(3)
        self.assertFalse(state.arrive(session, 4, 0, 0.02))

    def test_interaction_distance(self):
        state = Interaction()
        session = state.prepare(3)
        self.assertFalse(state.arrive(session, 3, 0.2, 0.02))

    def test_rbf_partition(self):
        weights = rbf_weights([-1, 1], 0, 1)
        self.assertEqual(weights, [0.5, 0.5])

    def test_rbf_locality(self):
        self.assertGreater(rbf_weights([0, 1], 0, 0.1)[0], 0.99)

    def test_rbf_far(self):
        self.assertAlmostEqual(sum(rbf_weights([0, 1], 100, 0.1)), 1)


if __name__ == "__main__":
    unittest.main()
