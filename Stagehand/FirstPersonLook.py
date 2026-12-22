from time import monotonic

import bpy
from mathutils import Vector, Quaternion
from .RegistrationUtils import safe_register_class, safe_remove_keymaps, safe_unregister_class

addon_keymaps = []
ACCELERATION_SECONDS = 1.0

class FirstPersonLook(bpy.types.Operator):
    bl_idname = "view3d.fps_alt_wasd"
    bl_label = "first person look Left Alt+WASD (Hold)"
    bl_options = {'REGISTER'}

    def invoke(self, context, event):
        if not (context.area and context.area.type == 'VIEW_3D'):
            return {'CANCELLED'}

        prefs = get_prefs()
        self.speed = prefs.speed * 0.2
        self._start_speed = self._target_speed = 0.0
        self._ramp_start = self._last_tick = monotonic()
        self.look_sens = prefs.look_sens

        self.rv3d = context.space_data.region_3d
        self.alt_held = True  # invoked by Left Alt press

        self.keys = {
            "W": False, "A": False, "S": False, "D": False,
            "Q": False, "E": False
        }
        self.last_x = event.mouse_x
        self.last_y = event.mouse_y

        self.xMin=context.region.x
        self.xMax=self.xMin+context.region.width
        self.yMin=context.region.y
        self.yMax=self.yMin+context.region.height

        self.skipNextMove=False

        self._timer = context.window_manager.event_timer_add(1.0 / 60.0, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def finish(self, context):
        wm = context.window_manager
        if getattr(self, "_timer", None) is not None:
            wm.event_timer_remove(self._timer)
            self._timer = None
        context.window.cursor_modal_restore()

    def _speed_at(self, now):
        progress = min(1.0, (now - self._ramp_start) / ACCELERATION_SECONDS)
        return self._start_speed + (self._target_speed - self._start_speed) * progress

    def _update_motion(self, shift, now):
        keys = self.keys
        direction = Vector((keys["D"] - keys["A"], keys["E"] - keys["Q"], keys["S"] - keys["W"]))
        target = self.speed * (12.0 if shift else 1.0) if direction.length_squared else 0.0
        if target != self._target_speed:
            # Clamp decreases immediately; only increases need a ramp.
            self._start_speed = min(self._speed_at(now), target)
            self._target_speed = target
            self._ramp_start = now
        return direction

    def modal(self, context, event):
        # Stop when Left Alt is released
        if event.type == 'LEFT_ALT' and event.value == 'RELEASE':
            self.alt_held = False
            self.finish(context)
            return {'FINISHED'}
        if event.type == 'LEFT_ALT' and event.value == 'PRESS':
            self.alt_held = True
        elif event.type != 'TIMER':
            self.alt_held = event.alt

        # Track key state
        if event.type in self.keys:
            if not self.alt_held:
                self.keys[event.type] = False
                return {'PASS_THROUGH'}

            self.keys[event.type] = (event.value != 'RELEASE')
            self._update_motion(event.shift, monotonic())
            return {'RUNNING_MODAL'}

        if event.type in {'LEFT_SHIFT', 'RIGHT_SHIFT'} and self.alt_held:
            self._update_motion(event.shift, monotonic())

        # Mouse look (Invert Y + rotate around camera/eye position)
        if event.type == 'MOUSEMOVE':
            if not self.alt_held:
                return {'PASS_THROUGH'}

            if self.skipNextMove:
                self.skipNextMove=False
                self.last_x=event.mouse_x
                self.last_y=event.mouse_y
                return {'RUNNING_MODAL'}
            
            dx = event.mouse_x - self.last_x
            dy = event.mouse_y - self.last_y

            #wrap mouse inside context window
            if (event.mouse_x<=self.xMin):
                bpy.context.window.cursor_warp(self.xMax-1,event.mouse_y)
                self.skipNextMove=True
            elif (event.mouse_x>=self.xMax):
                bpy.context.window.cursor_warp(self.xMin+1,event.mouse_y)
                self.skipNextMove=True
            if (event.mouse_y<=self.yMin):
                bpy.context.window.cursor_warp(event.mouse_x,self.yMax-1)
                self.skipNextMove=True
            elif(event.mouse_y>=self.yMax):
                bpy.context.window.cursor_warp(event.mouse_x,self.yMin+1)
                self.skipNextMove=True
            
            self.last_x = event.mouse_x
            self.last_y = event.mouse_y

            rv3d = self.rv3d

            if not rv3d.is_perspective:
                rv3d.view_perspective="PERSP"

            # Save the current eye position (camera position)
            dist = rv3d.view_distance
            eye = rv3d.view_location + (rv3d.view_rotation @ Vector((0, 0, dist)))

            # yaw around global Z
            yaw = Quaternion((0, 0, 1), -dx * self.look_sens)

            # pitch around view-local X (INVERTED Y: note the +dy instead of -dy)
            pitch_axis = rv3d.view_rotation @ Vector((1, 0, 0))
            pitch = Quaternion(pitch_axis, +dy * self.look_sens)

            new_rot = (yaw @ pitch) @ rv3d.view_rotation
            rv3d.view_rotation = new_rot

            # Recompute view_location so the eye stays fixed (FPS rotate-in-place)
            rv3d.view_location = eye - (new_rot @ Vector((0, 0, dist)))

            return {'RUNNING_MODAL'}


        # Movement update
        if event.type == 'TIMER':
            if not self.alt_held:
                return {'RUNNING_MODAL'}

            rv3d = self.rv3d
            now = monotonic()
            dt = min(now - self._last_tick, 0.1)
            self._last_tick = now
            move = self._update_motion(event.shift, now)

            if move.length_squared != 0:
                direction = rv3d.view_rotation @ move.normalized()
                rv3d.view_location += direction * self._speed_at(now) * dt

            return {'RUNNING_MODAL'}

        return {'PASS_THROUGH'}


def register_keymap():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if not kc:
        return

    km = kc.keymaps.new(name='3D View', space_type='VIEW_3D')

    # Left Alt press starts the operator; operator ends on Left Alt release.
    kmi = km.keymap_items.new(
        FirstPersonLook.bl_idname,
        type='LEFT_ALT',
        value='PRESS'
    )

    addon_keymaps.append((km, kmi))


def get_prefs():
    class Fallback:
        speed = 10.0
        look_sens = 0.002
    return Fallback()


def unregister_keymap():
    safe_remove_keymaps(addon_keymaps)


def register():    
    safe_register_class(FirstPersonLook)
    register_keymap()


def unregister():
    unregister_keymap()
    safe_unregister_class(FirstPersonLook)
