"""Depth-limited single scattering in homogeneous fog for Stage Engine."""

import numpy as np

from .StageLighting import LIGHT_ATTENUATION, LIGHT_BLOCK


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
    screenUV = position * 0.5 + 0.5;
    gl_Position = vec4(position, 0.0, 1.0);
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
    if (lightData.positionType.w > 0.5) {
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

VOLUME_FRAGMENT = VIEW_FUNCTIONS + LIGHT_ATTENUATION + VOLUME_SHADOW + '''
void main() {
    vec3 origin, direction;
    float distance;
    cameraRay(origin, direction, distance);
    const int steps = 64;
    float density = volumeView.fog.x;
    // Equiangular sampling concentrates local-light samples near the emitter,
    // so narrow stage beams do not disappear between uniform camera-ray steps.
    vec3 lightDelta = lightData.positionType.xyz - origin;
    float closest = dot(lightDelta, direction);
    float perpendicular = max(length(lightDelta - closest * direction), 0.1);
    float angleStart = atan(-closest / perpendicular);
    float angleEnd = atan((distance - closest) / perpendicular);
    vec3 scattered = vec3(0.0);
    for (int index = 0; index < steps; ++index) {
        float start = distance * float(index) / float(steps);
        float end = distance * float(index + 1) / float(steps);
        if (lightData.positionType.w > 0.5) {
            start = clamp(closest + perpendicular * tan(mix(angleStart, angleEnd,
                float(index) / float(steps))), 0.0, distance);
            end = clamp(closest + perpendicular * tan(mix(angleStart, angleEnd,
                float(index + 1) / float(steps))), 0.0, distance);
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
        'position': ((-1, -1), (3, -1), (-1, 3)),
    })
    return volume_shader, composite_shader, batch


class VolumePass:
    """Transient buffers; the caller owns the GPU state and target framebuffer."""

    def __init__(self, width, height, view_projection, view, perspective, ambient, density, shaders):
        import gpu

        self.shaders = shaders
        self.width, self.height = width, height
        self.volume_size = max(1, width // 2), max(1, height // 2)
        self.color = gpu.types.GPUTexture((width, height), format='RGBA32F')
        self.depth = gpu.types.GPUTexture((width, height), format='DEPTH_COMPONENT32F')
        self.surface = gpu.types.GPUFrameBuffer(depth_slot=self.depth, color_slots=(self.color,))
        self.scattering = gpu.types.GPUTexture(self.volume_size, format='RGBA32F')
        self.scattering.filter_mode(True)
        self.volume = gpu.types.GPUFrameBuffer(color_slots=(self.scattering,))
        with self.volume.bind():
            gpu.state.viewport_set(0, 0, *self.volume_size)
            gpu.state.active_framebuffer_get().clear(color=(0, 0, 0, 0))
        eye = view.inverted().translation
        self.eye = eye
        values = list(np.array(view_projection.inverted()).T.ravel())
        values.extend((*eye, float(perspective)))
        # Bound the homogeneous medium to 100 scene units along the camera ray.
        values.extend((density, 100.0, 0.0, 0.0))
        values.extend((*ambient, 0.0))
        values = np.array(values, dtype=np.float32)
        self.uniforms = gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', len(values), values))

    def draw_light(self, light_buffer, shadow_texture):
        import gpu

        shader, _, batch = self.shaders
        with self.volume.bind():
            gpu.state.viewport_set(0, 0, *self.volume_size)
            gpu.state.depth_test_set('NONE')
            gpu.state.depth_mask_set(False)
            gpu.state.blend_set('ADDITIVE_PREMULT')
            shader.bind()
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
        shader.uniform_block('volumeView', self.uniforms)
        shader.uniform_sampler('sceneDepth', self.depth)
        shader.uniform_sampler('sceneColor', self.color)
        shader.uniform_sampler('volumeColor', self.scattering)
        batch.draw(shader)
