"""Depth-limited single scattering in homogeneous fog for Stage Engine."""

import numpy as np
from math import ceil, floor, pi, tan
from mathutils import Vector

from .StageLighting import CachedUniformBuffer, LIGHT_ATTENUATION, LIGHT_BLOCK


VIEW_BLOCK = '''
struct StageVolumeView {
    mat4 inverseViewProjection;
    vec4 eyePerspective;
    vec4 fog;
    vec4 ambient;
};
'''

FULLSCREEN_VERTEX = '''
void main() {
    screenUV = mix(screenRect.xy, screenRect.zw, position * 0.5 + 0.5);
    gl_Position = vec4(screenUV * 2.0 - 1.0, 0.0, 1.0);
}
'''

VIEW_FUNCTIONS = '''
vec3 unprojectPoint(float depth) {
    vec4 point = volumeView.inverseViewProjection * vec4(screenUV * 2.0 - 1.0, depth * 2.0 - 1.0, 1.0);
    return point.xyz / point.w;
}

void cameraRay(out vec3 origin, out vec3 direction, out float distance) {
    float depth = texture(sceneDepth, screenUV).r;
    origin = volumeView.eyePerspective.w > 0.5
        ? volumeView.eyePerspective.xyz : unprojectPoint(0.0);
    vec3 endpoint = unprojectPoint(min(depth, 0.999999));
    vec3 delta = endpoint - origin;
    float rayLength = length(delta);
    direction = delta / max(rayLength, 0.000001);
    distance = depth < 0.999999 ? min(rayLength, volumeView.fog.y) : volumeView.fog.y;
}
'''

VOLUME_SHADOW = '''
float volumeShadow(vec3 position) {
    if (lightData.parameters.y < 0.5) return 1.0;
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
    if (clip.w <= 0.0) return 1.0;
    vec3 projected = clip.xyz / clip.w * 0.5 + 0.5;
    if (any(lessThan(projected, vec3(0.0))) ||
        any(greaterThan(projected, vec3(1.0)))) return 1.0;
    ivec2 tile = ivec2(face % 3, face / 3) * int(lightData.parameters.z);
    ivec2 pixel = clamp(ivec2(projected.xy * lightData.parameters.z), ivec2(0),
                        ivec2(int(lightData.parameters.z) - 1));
    float stored = texelFetch(shadowAtlas, tile + pixel, 0).r;
    return projected.z - 0.00001 <= stored ? 1.0 : 0.0;
}
'''

BEAM_INTERVAL = '''
bool beamInterval(vec3 origin, vec3 ray, inout float lower, inout float upper) {
    if (lightData.positionType.w != 2.0) return true;
    vec3 offset = origin - lightData.positionType.xyz;
    vec3 axis = lightData.directionEnergy.xyz;
    float axialOrigin = dot(offset, axis);
    float axialRay = dot(ray, axis);
    // Clip the back half of the double cone first.
    if (abs(axialRay) < 1e-7) {
        if (axialOrigin < 0.0) return false;
    } else if (axialRay > 0.0) {
        lower = max(lower, -axialOrigin / axialRay);
    } else {
        upper = min(upper, -axialOrigin / axialRay);
    }
    if (upper <= lower) return false;
    float cosineSquared = lightData.colorOuter.w * lightData.colorOuter.w;
    float a = axialRay * axialRay - cosineSquared;
    float b = 2.0 * (axialOrigin * axialRay - cosineSquared * dot(offset, ray));
    float c = axialOrigin * axialOrigin - cosineSquared * dot(offset, offset);
    if (abs(a) < 1e-7) {
        if (abs(b) < 1e-7) {
            if (c < 0.0) return false;
        } else if (b > 0.0) {
            lower = max(lower, -c / b);
        } else {
            upper = min(upper, -c / b);
        }
    } else {
        float discriminant = b * b - 4.0 * a * c;
        if (discriminant < 0.0) {
            if (a < 0.0) return false;
        } else {
            float root = sqrt(max(discriminant, 0.0));
            // Stable quadratic roots, including rays starting on the cone.
            float q = -0.5 * (b + (b >= 0.0 ? root : -root));
            float first = abs(q) > 1e-12 ? q / a : -b / (2.0 * a);
            float second = abs(q) > 1e-12 ? c / q : first;
            float lowRoot = min(first, second);
            float highRoot = max(first, second);
            if (a < 0.0) {
                lower = max(lower, lowRoot);
                upper = min(upper, highRoot);
            } else if (axialRay > 0.0) {
                lower = max(lower, highRoot);
            } else {
                upper = min(upper, lowRoot);
            }
        }
    }
    float cutoff = lightData.parameters.w;
    if (cutoff > 0.0) {
        float centre = -dot(offset, ray);
        float discriminant = centre * centre - dot(offset, offset) + cutoff * cutoff;
        if (discriminant < 0.0) return false;
        float radius = sqrt(discriminant);
        lower = max(lower, centre - radius);
        upper = min(upper, centre + radius);
    }
    return upper > lower;
}
'''

VOLUME_FRAGMENT = VIEW_FUNCTIONS + LIGHT_ATTENUATION + VOLUME_SHADOW + BEAM_INTERVAL + '''
void main() {
    vec3 origin, direction;
    float distance;
    cameraRay(origin, direction, distance);
    float lower = 0.0;
    float upper = distance;
    if (!beamInterval(origin, direction, lower, upper)) {
        color = vec4(0.0);
        return;
    }
    int steps = max(1, int(volumeView.fog.z));
    float density = volumeView.fog.x;
    // Equiangular sampling concentrates local-light samples near the emitter,
    // so narrow stage beams do not disappear between uniform camera-ray steps.
    vec3 lightDelta = lightData.positionType.xyz - origin;
    float closest = dot(lightDelta, direction);
    float perpendicular = max(length(lightDelta - closest * direction), 0.1);
    float angleStart = atan((lower - closest) / perpendicular);
    float angleEnd = atan((upper - closest) / perpendicular);
    vec3 scattered = vec3(0.0);
    for (int index = 0; index < steps; ++index) {
        float start = mix(lower, upper, float(index) / float(steps));
        float end = mix(lower, upper, float(index + 1) / float(steps));
        if (lightData.positionType.w > 0.5) {
            start = clamp(closest + perpendicular * tan(mix(angleStart, angleEnd,
                float(index) / float(steps))), lower, upper);
            end = clamp(closest + perpendicular * tan(mix(angleStart, angleEnd,
                float(index + 1) / float(steps))), lower, upper);
        }
        float travelled = (start + end) * 0.5;
        float stepOpacity = 1.0 - exp(-density * (end - start));
        vec3 position = origin + direction * travelled;
        vec3 toLight;
        float lightDistance;
        float attenuation = lightAttenuation(position, true, toLight, lightDistance);
        if (attenuation <= 0.0) continue;
        float transmittance = exp(-density * (start + lightDistance));
        // Isotropic phase: incident energy uses the surface Lambert normalization.
        scattered += lightData.colorOuter.rgb * attenuation * 0.25 * stepOpacity
            * transmittance * volumeShadow(position);
    }
    color = vec4(scattered, 0.0);
}
'''

COMPOSITE_FRAGMENT = VIEW_FUNCTIONS + '''
void main() {
    vec3 origin, direction;
    float distance;
    cameraRay(origin, direction, distance);
    float transmittance = exp(-volumeView.fog.x * distance);
    vec4 surface = texture(sceneColor, screenUV);
    vec3 scattered = texture(volumeColor, screenUV).rgb;
    vec3 ambient = volumeView.ambient.rgb * (1.0 - transmittance);
    float alpha = 1.0 - (1.0 - surface.a) * transmittance;
    color = vec4(surface.rgb * transmittance + scattered + ambient, alpha);
    gl_FragDepth = texture(sceneDepth, screenUV).r;
}
'''


def create_shaders():
    import gpu
    from gpu_extras.batch import batch_for_shader

    def info():
        interface = gpu.types.GPUStageInterfaceInfo('stage_volume_screen')
        interface.smooth('VEC2', 'screenUV')
        result = gpu.types.GPUShaderCreateInfo()
        result.vertex_in(0, 'VEC2', 'position')
        result.push_constant('VEC4', 'screenRect')
        result.vertex_out(interface)
        result.fragment_out(0, 'VEC4', 'color')
        result.typedef_source(VIEW_BLOCK + LIGHT_BLOCK)
        result.uniform_buf(0, 'StageVolumeView', 'volumeView')
        result.sampler(0, 'FLOAT_2D', 'sceneDepth')
        result.vertex_source(FULLSCREEN_VERTEX)
        return result

    volume = info()
    volume.uniform_buf(1, 'StageLight', 'lightData')
    volume.sampler(1, 'FLOAT_2D', 'shadowAtlas')
    volume.fragment_source(VOLUME_FRAGMENT)
    volume_shader = gpu.shader.create_from_info(volume)
    composite = info()
    composite.sampler(1, 'FLOAT_2D', 'sceneColor')
    composite.sampler(2, 'FLOAT_2D', 'volumeColor')
    composite.depth_write('ANY')
    composite.fragment_source(COMPOSITE_FRAGMENT)
    composite_shader = gpu.shader.create_from_info(composite)
    batch = batch_for_shader(volume_shader, 'TRIS', {
        'position': ((-1, -1), (1, -1), (1, 1), (-1, 1)),
    }, indices=((0, 1, 2), (0, 2, 3)))
    return volume_shader, composite_shader, batch


class VolumePass:
    """Reusable attachments and camera buffer owned by one render-engine instance."""

    def __init__(self, width, height, view_projection, view, perspective, ambient, density, shaders,
                 samples=64, resolution=50):
        import gpu

        self.shaders = shaders
        self.width, self.height = width, height
        self.resolution = resolution
        self.volume_size = max(1, width * resolution // 100), max(1, height * resolution // 100)
        self.color = gpu.types.GPUTexture((width, height), format='RGBA32F')
        self.depth = gpu.types.GPUTexture((width, height), format='DEPTH_COMPONENT32F')
        self.surface = gpu.types.GPUFrameBuffer(depth_slot=self.depth, color_slots=(self.color,))
        self.scattering = gpu.types.GPUTexture(self.volume_size, format='RGBA32F')
        self.scattering.filter_mode(True)
        self.volume = gpu.types.GPUFrameBuffer(color_slots=(self.scattering,))
        self._view_buffer = CachedUniformBuffer()
        self.begin(view_projection, view, perspective, ambient, density, samples=samples)

    def begin(self, view_projection, view, perspective, ambient, density, samples=64):
        import gpu

        self.view_projection = view_projection.copy()
        # Clear every frame, including frames with no contributing lights.
        with self.volume.bind():
            gpu.state.viewport_set(0, 0, *self.volume_size)
            gpu.state.active_framebuffer_get().clear(color=(0, 0, 0, 0))
        eye = view.inverted().translation
        self.eye = eye
        inverse = view_projection.inverted()
        self.origins = []
        for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            point = inverse @ Vector((x, y, -1, 1))
            self.origins.append(eye if perspective else point.xyz / point.w)
        values = list(np.array(inverse).T.ravel())
        values.extend((*eye, float(perspective)))
        # Bound the homogeneous medium to 100 scene units along the camera ray.
        values.extend((density, 100.0, float(samples), 0.0))
        values.extend((*ambient, 0.0))
        values = np.array(values, dtype=np.float32)
        self.uniforms = self._view_buffer.update(values)

    def light_rect(self, light):
        if light['volume_energy'] <= 0.0:
            return None
        if light['kind'] != 2:
            return (0.0, 0.0, 1.0, 1.0)
        return spot_screen_rect(light, self.view_projection, self.origins, self.volume_size)

    def draw_light(self, light_buffer, shadow_texture, rect):
        import gpu

        shader, _, batch = self.shaders
        with self.volume.bind():
            gpu.state.viewport_set(0, 0, *self.volume_size)
            gpu.state.depth_test_set('NONE')
            gpu.state.depth_mask_set(False)
            gpu.state.blend_set('ADDITIVE_PREMULT')
            shader.bind()
            shader.uniform_float('screenRect', rect)
            shader.uniform_block('volumeView', self.uniforms)
            shader.uniform_block('lightData', light_buffer)
            shader.uniform_sampler('sceneDepth', self.depth)
            shader.uniform_sampler('shadowAtlas', shadow_texture)
            batch.draw(shader)

    def composite(self):
        import gpu

        _, shader, batch = self.shaders
        gpu.state.depth_test_set('ALWAYS')
        gpu.state.depth_mask_set(True)
        gpu.state.blend_set('NONE')
        shader.bind()
        shader.uniform_float('screenRect', (0, 0, 1, 1))
        shader.uniform_block('volumeView', self.uniforms)
        shader.uniform_sampler('sceneDepth', self.depth)
        shader.uniform_sampler('sceneColor', self.color)
        shader.uniform_sampler('volumeColor', self.scattering)
        batch.draw(shader)


def spot_screen_rect(light, view_projection, origins, resolution):
    """Conservative projection of the finite beam's enclosing square pyramid.

    Beams crossing the camera plane fall back to the full screen; per-ray cone
    clipping still applies and prevents missing near-camera/behind-camera beams.
    """
    position = light['matrix'].translation
    distance = max((origin - position).length for origin in origins) + 100.0
    if light['cutoff'] > 0.0:
        distance = min(distance, light['cutoff'])
    half_angle = min(light['spot_angle'] * 0.5, pi * 0.5 - 1e-6)
    radius = distance * tan(half_angle)
    points = [position]
    points.extend(light['matrix'] @ Vector((x * radius, y * radius, -distance))
                  for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)))
    clip = [view_projection @ point.to_4d() for point in points]
    for axis in range(2):
        if all(point[axis] < -point.w for point in clip) or all(point[axis] > point.w for point in clip):
            return None
    if any(point.w <= 1e-5 for point in clip):
        return (0.0, 0.0, 1.0, 1.0)
    projected = [(point.x / point.w * 0.5 + 0.5, point.y / point.w * 0.5 + 0.5) for point in clip]
    width, height = resolution
    # Include the bilinear reconstruction footprint at the beam boundary.
    left = max(0, floor(min(point[0] for point in projected) * width) - 2)
    right = min(width, ceil(max(point[0] for point in projected) * width) + 2)
    bottom = max(0, floor(min(point[1] for point in projected) * height) - 2)
    top = min(height, ceil(max(point[1] for point in projected) * height) + 2)
    if left >= right or bottom >= top:
        return None
    return left / width, bottom / height, right / width, top / height
