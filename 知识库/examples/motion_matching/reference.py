"""CPU teaching models, independent of Unreal and MotionSymphony."""
import bisect
import math


def feature_statistics(rows, epsilon=1e-6):
    if not rows or not rows[0] or epsilon <= 0:
        raise ValueError("nonempty rows and positive epsilon required")
    dimension = len(rows[0])
    if any(len(row) != dimension or not all(math.isfinite(value) for value in row) for row in rows):
        raise ValueError("finite rectangular feature table required")
    means = [sum(row[index] for row in rows) / len(rows) for index in range(dimension)]
    scales = [max(math.sqrt(sum((row[index] - means[index]) ** 2 for row in rows) / len(rows)), epsilon)
              for index in range(dimension)]
    return means, scales


def feature_cost(query, candidate, scales, weights):
    if not (len(query) == len(candidate) == len(scales) == len(weights)):
        raise ValueError("feature lengths differ")
    values = []
    for current, target, scale, weight in zip(query, candidate, scales, weights):
        if not all(math.isfinite(value) for value in (current, target, scale, weight)) or scale <= 0 or weight < 0:
            raise ValueError("invalid scale, weight, or feature")
        values.append(weight * ((current - target) / scale) ** 2)
    return sum(values), values


def search(query, candidates, scales, weights, required_tags=frozenset(), continuing_id=None, switch_penalty=0):
    if not math.isfinite(switch_penalty) or switch_penalty < 0:
        raise ValueError("invalid switching penalty")
    best = None
    for candidate in candidates:
        if not candidate["valid"] or not required_tags.issubset(candidate["tags"]):
            continue
        cost, components = feature_cost(query, candidate["features"], scales, weights)
        cost += 0 if candidate["id"] == continuing_id else switch_penalty
        record = (cost, candidate["id"], components)
        if best is None or record[:2] < best[:2]:
            best = record
    return best


def distance_time(times, distances, target):
    if len(times) != len(distances) or not times or not math.isfinite(target):
        raise ValueError("invalid curve")
    if not all(math.isfinite(value) for value in times + distances):
        raise ValueError("nonfinite curve")
    if any(second <= first for first, second in zip(times, times[1:])):
        raise ValueError("times must increase")
    if any(second < first for first, second in zip(distances, distances[1:])):
        raise ValueError("distance must be nondecreasing")
    if target <= distances[0]:
        return times[0]
    if target >= distances[-1]:
        return times[-1]
    upper = bisect.bisect_left(distances, target)
    if distances[upper] == target:
        return times[upper]
    lower = upper - 1
    fraction = (target - distances[lower]) / (distances[upper] - distances[lower])
    return times[lower] + fraction * (times[upper] - times[lower])


def decay_offset(offset, velocity, rate, elapsed):
    if not all(math.isfinite(value) for value in (offset, velocity, rate, elapsed)) or rate <= 0 or elapsed < 0:
        raise ValueError("invalid decay input")
    coefficient = velocity + rate * offset
    exponential = math.exp(-rate * elapsed)
    return ((offset + coefficient * elapsed) * exponential,
            (velocity - rate * coefficient * elapsed) * exponential)


def contact_local(point_world, root_world, root_yaw):
    if not all(math.isfinite(value) for value in (*point_world, *root_world, root_yaw)):
        raise ValueError("invalid contact transform")
    relative_x = point_world[0] - root_world[0]
    relative_y = point_world[1] - root_world[1]
    cosine, sine = math.cos(root_yaw), math.sin(root_yaw)
    return (cosine * relative_x + sine * relative_y, -sine * relative_x + cosine * relative_y)


def catmull_phase(knots, phase):
    if len(knots) != 4 or not all(math.isfinite(value) for value in (*knots, phase)):
        raise ValueError("four finite periodic knots required")
    segment = ((phase % (2 * math.pi)) / (2 * math.pi)) * 4
    index = int(segment)
    fraction = segment - index
    first, second, third, fourth = (knots[(index + offset) % 4] for offset in (-1, 0, 1, 2))
    return 0.5 * ((2 * second) + (-first + third) * fraction
                  + (2 * first - 5 * second + 4 * third - fourth) * fraction ** 2
                  + (-first + 3 * second - 3 * third + fourth) * fraction ** 3)


class Interaction:
    def __init__(self):
        self.phase = "Idle"
        self.session = 0
        self.object_version = None
        self.motion_owner = "player"

    def prepare(self, object_version):
        if self.phase != "Idle":
            raise ValueError("interaction already active")
        self.session += 1
        self.object_version = object_version
        self.phase = "Approach"
        self.motion_owner = "approach"
        return self.session

    def arrive(self, session, object_version, error, tolerance):
        if self.phase != "Approach" or session != self.session or object_version != self.object_version:
            return False
        if not all(math.isfinite(value) for value in (error, tolerance)) or error < 0 or tolerance < 0:
            raise ValueError("invalid arrival tolerance")
        if error > tolerance:
            return False
        self.phase = "Contact"
        self.motion_owner = "contact"
        return True

    def finish(self, session):
        if self.phase != "Contact" or session != self.session:
            return False
        self.cancel()
        return True

    def cancel(self):
        self.phase = "Idle"
        self.motion_owner = "player"
        self.object_version = None


def rbf_weights(centers, query, sigma):
    if not centers or not all(math.isfinite(value) for value in centers) or not math.isfinite(query) or not math.isfinite(sigma) or sigma <= 0:
        raise ValueError("invalid RBF input")
    logs = [-((query - center) / sigma) ** 2 for center in centers]
    maximum = max(logs)
    scores = [math.exp(value - maximum) for value in logs]
    total = sum(scores)
    return [value / total for value in scores]
