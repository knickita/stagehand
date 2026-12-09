"""Direct lighting and shadow projections for Stage Engine's white surfaces.

Area lights currently use their centre as a single emitter (hard shadows).
World lighting, light node trees and indirect illumination are not evaluated.
"""

from math import ceil, cos, floor, pi, tan

import numpy as np
from mathutils import Matrix, Vector


SHADOW_SIZE = 512
CUBE_DIRECTIONS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0),
                   (0, -1, 0), (0, 0, 1), (0, 0, -1))

class CachedUniformBuffer:
    """Keep GPU storage and upload only changed values of the same layout."""

    def __init__(self):
        self.buffer = None
        self.values = None

    def update(self, values):
        import gpu

        values = np.asarray(values, dtype=np.float32).ravel()
        if self.values is not None and np.array_equal(self.values, values):
            return self.buffer
        data = gpu.types.Buffer('FLOAT', len(values), values)
        if self.buffer is None or self.values.size != values.size:
            self.buffer = gpu.types.GPUUniformBuf(data)
        else:
            self.buffer.update(data)
        self.values = values.copy()
        return self.buffer


LIGHT_BLOCK = '''
struct StageLight {
    mat4 shadowMatrix[6];
    vec4 positionType;
    vec4 directionEnergy;
    vec4 colorOuter;
    vec4 parameters;
    vec4 volumeParameters;
};
'''

LIGHT_ATTENUATION = '''
float lightAttenuation(vec3 position, bool volume, out vec3 toLight, out float lightDistance) {
    toLight = -lightData.directionEnergy.xyz;
    lightDistance = 0.0;
    float attenuation = volume ? lightData.volumeParameters.x : lightData.directionEnergy.w;
    float kind = lightData.positionType.w;
    if (kind > 0.5) {
        vec3 delta = lightData.positionType.xyz - position;
        float distanceSquared = max(dot(delta, delta), volume ? 0.01 : 0.000001);
        lightDistance = sqrt(distanceSquared);
        toLight = delta / lightDistance;
        attenuation /= distanceSquared;
        float cone = dot(-toLight, lightData.directionEnergy.xyz);
        if (kind > 1.5 && kind < 2.5) {
            float outer = lightData.colorOuter.w;
            float inner = lightData.parameters.x;
            attenuation *= inner > outer + 0.000001
                ? smoothstep(outer, inner, cone) : step(outer, cone);
        }
        if (kind > 2.5) {
            attenuation *= max(cone, 0.0);
            attenuation *= step(lightData.colorOuter.w, cone);
        }
        if (lightData.parameters.w > 0.0) {
            float ratio = distanceSquared /
                (lightData.parameters.w * lightData.parameters.w);
            attenuation *= pow(max(1.0 - ratio * ratio, 0.0), 2.0);
        }
    }
    return attenuation;
}
'''

LIGHT_FRAGMENT = LIGHT_ATTENUATION + '''
struct SurfaceShadow {
    vec3 projected;
    vec3 dx;
    vec3 dy;
    float clipW;
    int face;
};

SurfaceShadow surfaceShadow(vec3 position) {
    int face = 0;
    if (lightData.positionType.w == 1.0 || lightData.positionType.w == 3.0) {
        vec3 delta = position - lightData.positionType.xyz;
        vec3 magnitude = abs(delta);
        if (magnitude.x >= magnitude.y && magnitude.x >= magnitude.z)
            face = delta.x > 0.0 ? 0 : 1;
        else if (magnitude.y >= magnitude.z)
            face = delta.y > 0.0 ? 2 : 3;
        else
            face = delta.z > 0.0 ? 4 : 5;
    }
    vec4 clip = lightData.shadowMatrix[face] * vec4(position, 1.0);
    SurfaceShadow result;
    result.clipW = clip.w;
    result.face = face;
    // Keep derivatives outside per-fragment branches/discards. The PCF receiver
    // bias needs valid neighbouring fragments even at the edge of a spot cone.
    float divisor = abs(clip.w) > 1e-8 ? clip.w : 1e-8;
    result.projected = clip.xyz / divisor * 0.5 + 0.5;
    result.dx = dFdx(result.projected);
    result.dy = dFdy(result.projected);
    return result;
}

float shadowVisibility(SurfaceShadow shadow, float incidence) {
    if (shadow.clipW <= 0.0) return 1.0;
    vec3 projected = shadow.projected;
    if (any(lessThan(projected, vec3(0.0))) ||
        any(greaterThan(projected, vec3(1.0)))) return 1.0;
    ivec2 tile = ivec2(shadow.face % 3, shadow.face / 3) * int(lightData.parameters.z);
    ivec2 pixel = ivec2(projected.xy * lightData.parameters.z);
    // Compare each tap against the receiver plane at that texel's centre.
    // A constant bias alone leaves sloped surfaces shadowing themselves.
    vec3 dx = shadow.dx;
    vec3 dy = shadow.dy;
    float determinant = dx.x * dy.y - dx.y * dy.x;
    vec2 slope = abs(determinant) > 1e-12
        ? vec2(dx.z * dy.y - dy.z * dx.y, dx.x * dy.z - dy.x * dx.z) / determinant
        : vec2(0.0);
    float bias = max(0.000005, 0.00005 * (1.0 - incidence));
    float visibility = 0.0;
    for (int y = -1; y <= 1; ++y) {
        for (int x = -1; x <= 1; ++x) {
            ivec2 localPixel = clamp(pixel + ivec2(x, y), ivec2(0),
                                    ivec2(int(lightData.parameters.z) - 1));
            float stored = texelFetch(shadowAtlas, tile + localPixel, 0).r;
            vec2 delta = (vec2(localPixel) + 0.5) / lightData.parameters.z - projected.xy;
            float receiverDepth = projected.z + dot(slope, delta);
            visibility += receiverDepth - bias <= stored ? 1.0 : 0.0;
        }
    }
    return visibility / 9.0;
}

void main() {
    vec3 normal = normalize(cross(dFdx(worldPosition), dFdy(worldPosition)));
    SurfaceShadow shadow;
    if (lightData.parameters.y > 0.5) shadow = surfaceShadow(worldPosition);
    vec3 toLight;
    float lightDistance;
    float attenuation = lightAttenuation(worldPosition, false, toLight, lightDistance);
    float incidence = max(dot(normal, toLight), 0.0);
    // In particular, do not fetch the nine shadow taps for pixels outside a
    // spot's cone or cutoff. Reject only exact zeros, without a quality threshold.
    if (attenuation <= 0.0 || incidence <= 0.0 ||
        all(lessThanEqual(lightData.colorOuter.rgb, vec3(0.0)))) discard;
    float visibility = lightData.parameters.y > 0.5 ? shadowVisibility(shadow, incidence) : 1.0;
    color = vec4(lightData.colorOuter.rgb * attenuation * incidence * visibility, 0.0);
}
'''


def spot_surface_rect(light, corners, view_projection, resolution):
    """Conservative pixel rectangle for a spot's contribution to scene surfaces.

    Scene bounds cap the cone along its axis, independently of shadow clipping
    and the volumetric distance. A square pyramid encloses the circular cone.
    """
    if not corners:
        return None
    position = light['matrix'].translation
    axis = light['direction']
    distance = max((corner - position).dot(axis) for corner in corners)
    if light['cutoff'] > 0.0:
        distance = min(distance, light['cutoff'])
    if distance <= 0.0:
        return None
    radius = distance * tan(min(light['spot_angle'] * 0.5, pi * 0.5 - 1e-6))
    # Construct an orthonormal basis: parent transforms can shear a light's
    # matrix, whereas the shader always evaluates a circular cone around axis.
    rotation = axis.to_track_quat('Z', 'Y').to_matrix()
    right, up = rotation.col[0], rotation.col[1]
    centre = position + axis * distance
    points = [position]
    points.extend(centre + right * (x * radius) + up * (y * radius)
                  for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)))
    clip = [view_projection @ point.to_4d() for point in points]
    for axis_index in range(2):
        if (all(point[axis_index] < -point.w for point in clip)
                or all(point[axis_index] > point.w for point in clip)):
            return None
    width, height = resolution
    # Perspective division cannot bound a pyramid crossing the camera plane.
    if any(point.w <= 1e-5 for point in clip):
        return (0, 0, width, height)
    projected = [(point.x / point.w * 0.5 + 0.5, point.y / point.w * 0.5 + 0.5) for point in clip]
    # Expand outward by two pixels to include rasterization/derivative helpers.
    left = max(0, floor(min(point[0] for point in projected) * width) - 2)
    right = min(width, ceil(max(point[0] for point in projected) * width) + 2)
    bottom = max(0, floor(min(point[1] for point in projected) * height) - 2)
    top = min(height, ceil(max(point[1] for point in projected) * height) + 2)
    return (left, bottom, right - left, top - bottom) if left < right and bottom < top else None


def scene_lights(depsgraph, context=None):
    """Snapshot evaluated light instances, including animation and visibility."""
    lights = []
    for instance in depsgraph.object_instances:
        obj = instance.object
        if obj.type != 'LIGHT' or not instance.show_self:
            continue
        if context is not None and not instance.is_instance:
            if not obj.original.visible_get(view_layer=context.view_layer,
                                            viewport=context.space_data):
                continue
        data = obj.data
        if data.type not in {'SUN', 'POINT', 'SPOT', 'AREA'}:
            continue
        energy = data.energy
        energy *= 2.0 ** getattr(data, 'exposure', 0.0)
        diffuse_energy = energy * getattr(data, 'diffuse_factor', 1.0)
        volume_energy = energy * getattr(data, 'volume_factor', 1.0)
        if max(diffuse_energy, volume_energy) <= 0.0:
            continue
        matrix = instance.matrix_world.normalized()
        direction = (matrix.to_3x3() @ Vector((0, 0, -1))).normalized()
        color = np.array(data.color, dtype=np.float32)
        if getattr(data, 'use_temperature', False):
            color *= np.array(data.temperature_color, dtype=np.float32)
        kind = {'SUN': 0, 'POINT': 1, 'SPOT': 2, 'AREA': 3}[data.type]
        half_angle = getattr(data, 'spot_size', pi) * 0.5
        outer = cos(half_angle)
        inner = outer + (1.0 - outer) * getattr(data, 'spot_blend', 0.0)
        if kind == 3:
            outer = cos(getattr(data, 'spread', pi) * 0.5)
        normalization = pi if kind == 0 else 4.0 * pi * pi
        lights.append({
            'kind': kind, 'matrix': matrix.copy(), 'direction': direction,
            'color': color, 'energy': diffuse_energy / normalization,
            'volume_energy': volume_energy / normalization,
            'outer': outer, 'inner': inner, 'shadow': data.use_shadow,
            'spot_angle': getattr(data, 'spot_size', pi),
            'near': max(0.001, getattr(data, 'shadow_buffer_clip_start', 0.05)),
            'cutoff': data.cutoff_distance if data.use_custom_distance else 0.0,
        })
    return lights


def scene_bounds(geometry):
    meshes, instances = geometry
    corners = []
    bounds = {}
    for key, matrix in instances:
        if key not in bounds:
            vertices = meshes[key][0]
            minimum, maximum = vertices.min(axis=0), vertices.max(axis=0)
            bounds[key] = [Vector((x, y, z))
                           for x in (minimum[0], maximum[0])
                           for y in (minimum[1], maximum[1])
                           for z in (minimum[2], maximum[2])]
        corners.extend(matrix @ corner for corner in bounds[key])
    return corners


def shadow_matrices(light, corners, fog_origin=None, fog_distance=100.0):
    if light['kind'] == 0:
        view = light['matrix'].inverted()
        bounds = np.array([view @ corner for corner in corners])
        low, high = bounds.min(axis=0), bounds.max(axis=0)
        padding = np.maximum((high - low) * 0.02, 0.01)
        low, high = low - padding, high + padding
        if fog_origin is not None:
            # Keep caster XY coverage tight; extend depth through the medium so
            # volumetric shadows continue beyond the last surface in the scene.
            origin_z = (view @ fog_origin).z
            low[2] = min(low[2], origin_z - fog_distance)
            high[2] = max(high[2], origin_z + fog_distance)
        span, centre = high - low, high + low
        projection = Matrix(((2 / span[0], 0, 0, -centre[0] / span[0]),
                             (0, 2 / span[1], 0, -centre[1] / span[1]),
                             (0, 0, -2 / span[2], centre[2] / span[2]),
                             (0, 0, 0, 1)))
        return [projection @ view]
    position = light['matrix'].translation
    near = light['near']
    far = max(near * 2, max((corner - position).length for corner in corners) * 1.05)
    if fog_origin is not None:
        far = max(far, (position - fog_origin).length + fog_distance)
    projection = Matrix(((1, 0, 0, 0), (0, 1, 0, 0),
                         (0, 0, -(far + near) / (far - near), -2 * far * near / (far - near)),
                         (0, 0, -1, 0)))
    if light['kind'] == 2:
        # A spotlight only emits inside its cone; one perspective map covers it.
        half_angle = min(light['spot_angle'] * 0.5, pi * 0.5 - 1e-6)
        focal = 1.0 / tan(half_angle)
        projection[0][0] = projection[1][1] = focal
        return [projection @ light['matrix'].inverted()]
    matrices = []
    for direction in CUBE_DIRECTIONS:
        rotation = Vector(direction).to_track_quat('-Z', 'Y').to_matrix().to_4x4()
        matrices.append(projection @ (Matrix.Translation(position) @ rotation).inverted())
    return matrices


def light_uniforms(light, matrices):
    """Pack std140 matrices column by column, followed by aligned vec4 fields."""
    values = []
    for index in range(6):
        values.extend(np.array(matrices[min(index, len(matrices) - 1)]).T.ravel())
    values.extend((*light['matrix'].translation, light['kind']))
    values.extend((*light['direction'], light['energy']))
    values.extend((*light['color'], light['outer']))
    values.extend((light['inner'], float(light['shadow']), SHADOW_SIZE, light['cutoff']))
    values.extend((light['volume_energy'], 0.0, 0.0, 0.0))
    return np.array(values, dtype=np.float32)
