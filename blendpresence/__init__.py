import bpy
import os
import gpu
import time
import math
import re
import atexit
from urllib.parse import unquote, urlsplit

from .pypresence import Presence
from .pypresence import exceptions


bl_info = {
    "name": "BlendPresence",
    "description": "Discord Rich Presence for Blender",
    "author": "Abrasic",
    "version": (1, 8, 2),
    "blender": (2, 93, 9),
    "category": "System",
}

RPC_CLIENT_ID = "766373631424200705"
rpcClient = None


def connectRPC():
    global rpcClient
    rpcClient = Presence(RPC_CLIENT_ID)
    initialLoop = rpcClient.loop
    bpi.lastPayload = None
    bpi.lastPushTime = 0.0
    try:
        rpcClient.connect()
    except (OSError, AttributeError, AssertionError, RuntimeError, exceptions.PyPresenceException) as e:
        print("[BP] Unable to connect: " + str(e))
        disconnectRPC(clear=False)
        return False
    finally:
        if rpcClient.loop is not initialLoop:
            initialLoop.close()
    print("[BP] Connected!")
    return True


def disconnectRPC(clear=True):
    try:
        if clear and bpi.connected:
            rpcClient.clear()
    except Exception as e:
        print("[BP] RPC clear error: " + str(e))
    finally:
        bpi.connected = False
        bpi.lastPayload = None
        bpi.lastPushTime = 0.0
        if rpcClient is not None and not rpcClient.loop.is_closed():
            try:
                if rpcClient.sock_writer is not None:
                    rpcClient.close()
            except Exception as e:
                print("[BP] RPC close error: " + str(e))
            finally:
                if not rpcClient.loop.is_closed():
                    rpcClient.loop.close()


# VARS
class bpi:
    startTime = None
    connected = False
    isRendering = False
    renderedFrames = 0
    renderStartFrame = None
    timer = 5
    cycle_iter = 0
    cycle_time = time.time()
    animationStart = time.monotonic()
    lastPayload = None
    lastPushTime = 0.0
    nextAnimationFrame = math.inf
    GPUVendor = ""

    if bpy.app.version[0] == 2 and bpy.app.version[1] == 93:
        blendGPU = bpy.context.preferences.addons['cycles'].preferences.devices[0].name
    elif bpy.app.version[0] >= 3:
        blendGPU = gpu.platform.renderer_get()
        GPUVendor = gpu.platform.vendor_get()
    else:
        blendGPU = ""
        print("[BP] This version of Blender does not support 'Display GPU'.")

# HANDLERS
@bpy.app.handlers.persistent
def startRenderJobHandler(*args):
    bpi.isRendering = True
    bpi.renderStartFrame = bpy.context.scene.frame_current
    
    if bpy.context.preferences.addons[__name__].preferences.resetTimer:
        bpi.startTime = time.time()

@bpy.app.handlers.persistent
def endRenderJobHandler(*args):
    bpi.isRendering = False
    bpi.renderedFrames = 0
    bpi.renderStartFrame = None
    
    if bpy.context.preferences.addons[__name__].preferences.resetTimer:
        bpi.startTime = time.time()

@bpy.app.handlers.persistent
def postRenderHandler(*args):
    bpi.renderedFrames += 1
    
# FUNCTIONS
def updatePresenceTimer():
    updatePresence()
    return min(bpi.timer, max(0.1, bpi.nextAnimationFrame - time.monotonic()))


def limitPresenceText(text):
    if text is None:
        return None
    if len(text.strip()) < 2:
        return "  "
    if len(text) > 128:
        text = text.strip()
        if len(text) > 128:
            text = text[:127].rstrip() + "…"
    return text


def evalCustomText(text):
    return limitPresenceText(text)


def evalCustomUrl(text, *, image=False):
    url = text.strip()
    if re.search(r"[\s\x00-\x1f\x60\x7f<>\"{}|\\^]", url) or re.search(r"%(?![0-9a-fA-F]{2})", url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
        schemes = ("http", "https") if image else ("http", "https", "ftp", "ftps")
        if (parts.scheme not in schemes or not parts.hostname
                or parts.username is not None or parts.password is not None
                or port == 0):
            return False
        host = parts.hostname.rstrip(".")
        if ":" in host:
            if not parts.netloc.startswith("["):
                return False
        elif not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", host):
            return False
    except ValueError:
        return False
    return not image or unquote(parts.path).lower().endswith((".gif", ".webp", ".png"))


def imageUrls(text):
    return [url for value in text.split("|") if evalCustomUrl(url := value.strip(), image=True)]


def animationFrame(now, interval):
    elapsed = max(0.0, now - bpi.animationStart)
    frame = int(elapsed // interval)
    nextFrame = bpi.animationStart + (frame + 1) * interval
    bpi.nextAnimationFrame = min(bpi.nextAnimationFrame, nextFrame)
    return frame


def selectImage(urls, now, interval):
    if len(urls) > 1:
        return urls[animationFrame(now, interval) % len(urls)]
    return urls[0] if urls else None


MODE_ICONS = {
    "OBJECT": ("Object Mode", "object"),
    "EDIT_": ("Edit Mode", "edit"),
    "POSE": ("Pose Mode", "pose"),
    "SCULPT": ("Sculpt Mode", "sculpt_gpencil"),
    "PAINT_GPENCIL": ("Draw Mode", "paint_gpencil"),
    "PAINT_TEXTURE": ("Texture Paint Mode", "texture_paint"),
    "PAINT_VERTEX": ("Vertex Paint Mode", "vertex_paint"),
    "PAINT_WEIGHT": ("Weight Paint Mode", "weight_paint"),
    "PARTICLE": ("Particle Edit Mode", "particle_edit"),
}


def modeIcon(mode):
    for prefix, labelAndIcon in MODE_ICONS.items():
        if prefix in mode:
            return labelAndIcon
    return (mode.replace("_", " ").title() + " Mode" if mode else "Object Mode", None)


def animateText(text, fallback, style, frame, customFrames):
    base = (text or "").strip() or fallback
    if style == "custom_frames":
        frames = [value.strip() for value in customFrames.split("|") if value.strip()]
        if frames:
            value = frames[frame % len(frames)]
            return limitPresenceText(value if len(value) >= 2 else f"{value} {base}")
    elif style == "bar":
        position = frame % 5
        base = f"[{'░' * position}▓{'░' * (4 - position)}] {base}"
    elif style == "dots":
        dots = "." * (frame % 3 + 1)
        limit = 128 - len(dots)
        if len(base) > limit:
            base = base[:limit - 1].rstrip() + "…"
        base += dots
    elif style == "spinner":
        base = f"{'◐◓◑◒'[frame % 4]} {base}"
    return limitPresenceText(base)


def animatePresenceText(prefs, details, state, now, fallback):
    if prefs.enableTextAnim:
        animateDetails = prefs.enableDetails and prefs.textAnimTarget in {"details", "both"}
        animateState = prefs.enableState and prefs.textAnimTarget in {"state", "both"}
        if animateDetails or animateState:
            frame = animationFrame(now, prefs.textAnimInterval)
            if animateDetails:
                details = animateText(details, fallback, prefs.textAnimStyle, frame, prefs.textAnimCustomFrames)
            if animateState:
                state = animateText(state, fallback, prefs.textAnimStyle, frame, prefs.textAnimCustomFrames)
    return limitPresenceText(details), limitPresenceText(state)


def getCurrentScene():
    s = bpy.context.scene.name
    return "Default Scene" if s == "Scene" else f"Scene {s}"

def getObjectCount():
    objects = getattr(bpy.context, "selectable_objects", None)
    if objects is None:
        objects = [obj for obj in bpy.context.view_layer.objects if obj.visible_get() and not obj.hide_select]
    return f"{len(objects):,d} total objects"
    
def countScenePolygons():
    count = 0
    for e in bpy.context.scene.objects:
        if e.type == "MESH":
            count += len(e.data.polygons)
    return count


def getPolyCount():
    return f"{countScenePolygons():,d} total polys"


def formatCompactCount(count):
    if count < 1000:
        return str(count)
    thousands = round(count / 1000, 1)
    if thousands < 1000:
        return f"{thousands:.1f}".removesuffix(".0") + "K"
    return f"{count / 1_000_000:.1f}".removesuffix(".0") + "M"


def getCompactState():
    version = f"Blender {getVersionStr()}"
    if bpi.isRendering:
        scene = bpy.context.scene
        current = scene.frame_current
        # Blender uses the same render-init handler for a still and an animation.
        # A changed frame during this job confirms animation playback.
        if bpi.renderedFrames > 0 and bpi.renderStartFrame not in (None, current):
            step = scene.frame_step
            current_index = (current - scene.frame_start) // step + 1
            total = (scene.frame_end - scene.frame_start) // step + 1
            if total > 1 and 1 <= current_index <= total:
                return f"{version} · Rendering · Frame {current_index}/{total}"
        return f"{version} · Rendering · Frame {current}"
    mode, _ = modeIcon(bpy.context.mode or "")
    return f"{version} · {mode} · {formatCompactCount(countScenePolygons())} polys"

def getBoneCount():
    count = 0
    for e in bpy.context.scene.objects:
        if e.type == "ARMATURE":
            count += len(e.data.bones)
    return f"Working with {count:,d} bones"
    
def getMatCount():
    return f"{len(bpy.data.materials):,d} total materials"
    
def getFramesAnimated():
    if bpy.data.actions:
        ac = [action.frame_range for action in bpy.data.actions]
        k = (sorted(set([item for sublist in ac for item in sublist])))
        return f"{math.floor(k[-1]):,d} frames animated"
    else:
        return "  "
        
def getCurrentFrame():
    i = "Viewing frame"
    if bpy.context.screen.is_animation_playing:
       i = "Playing animation |"
       
    return f"{i} {bpy.context.scene.frame_current:,d}"   

def getFileName():
    prefs = bpy.context.preferences.addons[__name__].preferences
    name = bpy.path.display_name_from_filepath(bpy.data.filepath)
    if name == "":
        return None
    else:
        if prefs.fileNameRegex and re.search(prefs.fileNameRegex, name):
            return prefs.fileNameFallback
        else:
            return name

def readsize(b):
    for u in [' bytes', ' KB', ' MB', ' GB', ' TB']:
        if b < 1024.0 or u == ' PB':
            break
        b /= 1024.0
    return f"{b:.2f} {u}"
    
def getFileSize():
    p = bpy.data.filepath
    if p:
        return readsize(os.path.getsize(p))
    else:
        return None
    
def getVersionStr():
    ver = bpy.app.version
    return f"{ver[0]}.{ver[1]}.{ver[2]}"

def getRenderEngineStr():
    i = bpy.context.engine
    unique = [ # Engines with unique names
        ["PRMAN_RENDER", "Renderman"],
        ["LUXCORE", "LuxCore"]
    ]

    for e in unique:
        if e[0] == i:
            return e[1]

    # If this function hasn't returned yet, use this generic string:
    iformat = i.replace("BLENDER_", "").replace("_", " ")
    return iformat.title()

def getFrameRange():
    start = bpy.context.scene.frame_start
    end = bpy.context.scene.frame_end
    cursor = bpy.context.scene.frame_current
    return (cursor - start + 1, end - start + 1)
    
def getActiveObject():
    if bpy.context.active_object:
        return bpy.context.active_object.name
    else:
        return "  "

######## PRESENCE ########
def updatePresence(force=False):
    tick = time.monotonic()
    bpi.nextAnimationFrame = math.inf
    stateText = None
    detailsText = None
    smallIcon = None
    smallIconText = None
    buttonList = []
    largeIcon = 'blenderlogo'
    
    # Addon Preferences
    prefs = bpy.context.preferences.addons[__name__].preferences
    
    bpi.timer = prefs.generalUpdate
    if not prefs.generalEnable:
        if bpi.connected:
            disconnectRPC()
        return False

    modeLabel, modeImage = modeIcon(bpy.context.mode or "")

    # LARGE ICON
    if prefs.displayVersion:
        if prefs.displayEngine:

            engines = ['Redshift', 'Renderman', 'LuxCore']
            current_engine = getRenderEngineStr()
            for e in engines:
                if e == current_engine:
                    largeIcon = "blender_"+e.lower()
                    break

            largeIconText = getRenderEngineStr() + " Engine in " + getVersionStr()
        else:
            largeIconText = getVersionStr()
    else:
        if prefs.displayEngine:
            largeIconText = getRenderEngineStr()
        else:
            largeIconText = None

    if prefs.displayGPU:
        gpustr = bpi.blendGPU
        vendorstr = bpi.GPUVendor
        if gpustr and "NVIDIA GeForce" in gpustr:
            gpustr = gpustr.replace("NVIDIA GeForce ","")
            gpustr = gpustr.split("/", 1)[0]
            largeIconText = " | ".join(filter(None, (largeIconText, gpustr)))
        elif gpustr and "Quadro" in gpustr:
            gpustr = gpustr.split("/", 1)[0]
            largeIconText = " | ".join(filter(None, (largeIconText, gpustr)))
        elif gpustr and "Radeon" in gpustr:
            gpustr = gpustr.split("/", 1)[0]
            largeIconText = " | ".join(filter(None, (largeIconText, gpustr)))
        elif vendorstr and "Apple"  in vendorstr:
            vendorstr = vendorstr.split("/", 1)[0]
            largeIconText = " | ".join(filter(None, (largeIconText, vendorstr)))

    # SMALL ICON
    if prefs.displaySmallIcon:
        if prefs.iconSet == "mode" and modeImage:
            smallIconText = modeLabel
            smallIcon = modeImage
        elif prefs.iconSet == "workspace":
            spaces = {
                "Modeling": ["Modeling", "modeling"],
                "Sculpting": ["Sculpting", "sculpt_gpencil"],
                "UV Editing": ["UV Editing", "uv"],
                "Texture Paint": ["Texture Painting", "texture_paint"],
                "Shading": ["Shading", "shading"],
                "Animation": ["Animating", "animation"],
                "Rendering": ["Rendering", "rendering"],
                "Compositing": ["Compositing", "compositing"],
                "Geometry Nodes": ["Geometry Nodes", "geo_nodes"],
                "Scripting": ["Scripting", "scripting"],
            }

            spaceName = bpy.context.workspace.name

            for i in spaces:
                if i in spaceName:
                    smallIconText = spaces[i][0]
                    smallIcon = spaces[i][1]
    
    # BUTTONS
    
    if prefs.displayBtn1 and prefs.button1Label and evalCustomUrl(prefs.button1Url):
        buttonList.append({"label": prefs.button1Label, "url": prefs.button1Url.strip()})
    if prefs.displayBtn2 and prefs.button2Label and evalCustomUrl(prefs.button2Url):
        buttonList.append({"label": prefs.button2Label, "url": prefs.button2Url.strip()})
    if not buttonList:
        buttonList = None
    
    # DETAILS AND STATE
    if bpi.isRendering:
        smallIcon = "render"
        if prefs.displayRenderStats:
            smallIconText = f"Rendering... {bpy.context.scene.render.resolution_x}x{bpy.context.scene.render.resolution_y}"
        else:
            smallIconText = None
            
        # Rendering Details
        if prefs.enableDetails:
            if prefs.detailsType == "literal":
                if prefs.displayFileName and getFileName():
                    if prefs.displayDotBlend:
                        detailsText = f"Rendering {getFileName()}.blend"
                    else:
                        detailsText = f"Rendering {getFileName()}"
                else:
                    detailsText = "Working on a project" if prefs.displayFileName else "Rendering a project"
            else:
                detailsText = str(prefs.detailsCustomText)
            
        # Rendering State
        if bpi.renderedFrames > 0:
            frameRange = getFrameRange()
            if prefs.displayRenderStats:
                smallIconText = f"Rendering... {bpy.context.scene.render.resolution_x}x{bpy.context.scene.render.resolution_y}@{bpy.context.scene.render.fps}fps"
            else:
                smallIconText = None
            if prefs.displayFrames:
                percent=(frameRange[0]/frameRange[1])*100
                stateText = f"Frame {frameRange[0]} of {frameRange[1]} ({'{:.2f}%'.format(percent)})"
        else:
            if prefs.enableState and prefs.displayFrames:
                stateText = f"Frame {bpy.context.scene.frame_current}"
    else: # NOT RENDERING
        if prefs.enableDetails:
            if prefs.detailsType == "literal":
                if prefs.displayFileName and getFileName():
                    if prefs.displayDotBlend:
                        detailsText = f"{getFileName()}.blend"
                    else:
                        detailsText = f"{getFileName()}"
                else:
                    detailsText = "Working on a project"
            else:
                detailsText = evalCustomText(prefs.detailsCustomText)
        else:
            detailsText = "  "
        
        # Viewport State      
        displayTypes = {
            "custom" : evalCustomText,
            "scene" : getCurrentScene,
            "obj" : getObjectCount,
            "poly" : getPolyCount,
            "bone" : getBoneCount,
            "mat" : getMatCount,
            "frame" : getCurrentFrame,
            "anim" : getFramesAnimated,
            "size" : getFileSize,
            "active" : getActiveObject,
            "compact": getCompactState,
        }

        displayCycle = ["custom","scene","obj","poly","bone","mat","frame","anim","size","active"]
    
    if not bpi.isRendering: # Render state will always override this
        try:
            if prefs.stateCycle:
                now = time.time()
                if (now - bpi.cycle_time) > prefs.stateCycleEvery:
                    bpi.cycle_iter += 1
                    bpi.cycle_time = now
                
                if bpi.cycle_iter > len(displayTypes) - 1 :
                    bpi.cycle_iter = 0

                    if len(prefs.stateCustomText) == 0:
                        bpi.cycle_iter = 1

                if bpi.cycle_iter == 0:
                    stateText = evalCustomText(prefs.stateCustomText)
                else:
                    stateText = displayTypes[displayCycle[bpi.cycle_iter]]()

            elif prefs.stateType == "custom":
                stateText = evalCustomText(prefs.stateCustomText)
            else:
                stateText = displayTypes[prefs.stateType]()
        except KeyError as e:
            print("[BP] ERROR: " + str(e))

    if bpi.isRendering and prefs.enableState and prefs.stateType == "compact":
        stateText = getCompactState()

    # Image overrides are applied after the built-in viewport and render icons.
    largeUrls = imageUrls(prefs.customLargeIconUrl) if prefs.useCustomLargeIcon else []
    if bpi.isRendering and prefs.useRenderLargeIcon:
        largeUrls = imageUrls(prefs.renderLargeIconUrl) or largeUrls
    smallUrls = imageUrls(prefs.customSmallIconUrl) if prefs.useCustomSmallIcon else []
    largeIcon = selectImage(largeUrls, tick, prefs.imageCycleInterval) or largeIcon
    smallIcon = selectImage(smallUrls, tick, prefs.imageCycleInterval) or smallIcon

    fallback = "Rendering" if bpi.isRendering else modeLabel
    detailsText, stateText = animatePresenceText(prefs, detailsText, stateText, tick, fallback)
    payload = dict(
        start=bpi.startTime if prefs.enableTime else None,
        state=stateText,
        details=detailsText,
        small_image=smallIcon,
        small_text=smallIconText,
        large_image=largeIcon,
        large_text=largeIconText,
        buttons=buttonList,
    )
    return pushPresence(payload, force)


def pushPresence(payload, force=False):
    if not bpi.connected:
        bpi.connected = connectRPC()
        if not bpi.connected:
            return False
    if not force and payload == bpi.lastPayload and time.monotonic() - bpi.lastPushTime < 60.0:
        return False

    try:
        rpcClient.update(**payload)
    except exceptions.ServerError as e:
        print("[BP] ServerError: " + str(e))
        return False
    except (OSError, AssertionError, RuntimeError, exceptions.PyPresenceException) as e:
        print("[BP] RPC Connection Lost: " + str(e))
        disconnectRPC(clear=False)
        return False

    bpi.lastPayload = payload
    bpi.lastPushTime = time.monotonic()
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "PREFERENCES":
                area.tag_redraw()
    return True


class BLENDPRESENCE_OT_refresh_presence(bpy.types.Operator):
    bl_idname = "blendpresence.refresh_presence"
    bl_label = "Refresh Discord Now"
    bl_description = "Publish the current Rich Presence to Discord immediately"

    @classmethod
    def poll(cls, context):
        return context.preferences.addons[__name__].preferences.generalEnable

    def execute(self, context):
        if updatePresence(force=True):
            self.report({"INFO"}, "Discord presence refreshed")
            return {"FINISHED"}
        self.report({"WARNING"}, "Discord presence could not be refreshed")
        return {"CANCELLED"}


# PREFERENCES
class blendPresence(bpy.types.AddonPreferences):
    bl_idname = __name__
    
    # GENERAL SETTINGS
    generalEnable: bpy.props.BoolProperty(
        name = "Enabled",
        description = "Enable Discord Rich Presence",
        default = True,
    )
    
    generalUpdate: bpy.props.IntProperty(
        name = "Update Every",
        description = "How fast the presence will update in seconds. Lower is faster. Faster update rates may affect performance",
        default = 5,
        min = 1,
        max = 60
    )
    
    # LARGE ICON TOOLTIP
    displayEngine: bpy.props.BoolProperty(
        name = "Render Engine",
        description = "Displays the active render engine logo (if supported) on the large icon, as well as in the large icon text",
        default = True,
    )

    displayVersion: bpy.props.BoolProperty(
        name = "Blender Version",
        description = "Displays Blender version",
        default = True,
    )
    
    # SMALL ICON TOOLTIP
    displaySmallIcon: bpy.props.BoolProperty(
        name = "Enabled",
        description = "Toggles the small icon",
        default = True,
    )
    
    iconSet: bpy.props.EnumProperty(
        name = "Icon Set",
        items = (
            ("mode", "Active Mode", "Icon will change based on what viewport mode you're in"),
            ("workspace", "Active Workspace", "Icon will change based on the workspace you're in (Modelling, Animation, etc)"),
        ),
        default = "mode",
    )

    displayRenderStats: bpy.props.BoolProperty(
        name = "Render Stats",
        description = "Displays render information such as camera resolution and FPS where applicable",
        default = True,
    )
    
    displayGPU: bpy.props.BoolProperty(
        name = "Display GPU",
        description = "Displays the name of the GPU being used by Blender",
        default = False,
    )
    # BUTTONS
    displayBtn1: bpy.props.BoolProperty(
        name = "Button 1",
        description = "Create a button to be placed on the presence",
        default = False,
    )

    displayBtn2: bpy.props.BoolProperty(
        name = "Button 2",
        description = "Create a button to be placed on the presence",
        default = False,
    )
    
    button1Label: bpy.props.StringProperty(
        name = "Label",
        description = "The text displayed on the button. 32 characters max",
        default = "",
        maxlen = 32,
    )
    
    button1Url: bpy.props.StringProperty(
        name = "URL",
        description = "The full URL that users will be directed to on click. Example: 'https://google.com'",
        default = "",
    )

    button2Label: bpy.props.StringProperty(
        name = "Label",
        description = "The text displayed on the button. 32 characters max",
        default = "",
        maxlen = 32,
    )

    button2Url: bpy.props.StringProperty(
        name = "URL",
        description = "The full URL that users will be directed to on click. Example: 'https://google.com'",
        default = "",
    )

    # DETAILS
    enableDetails: bpy.props.BoolProperty(
        name = "Enabled",
        description = "Enables 'details' property. This is the top-most piece of text shown in the presence",
        default = True,
    )
    
    detailsType: bpy.props.EnumProperty(
        name = "Display",
        items = (
            ("literal", "Literal", "Changes depending on what you're doing (ex. while rendering, it will display 'Rendering a project')"),
            ("custom", "Custom", "A string that will display in the 'details' property. Two characters or longer"),
        ),
        default = "literal",
    )
    
    displayFileName: bpy.props.BoolProperty(
        name = "Display File Name",
        description = "Replace literal string to your .blend file name (ex. 'project.blend'). Your project must be saved to a file in order for this to work",
        default = True,
    )

    displayDotBlend: bpy.props.BoolProperty(
        name = ".blend",
        description = "Include .blend extension in file name",
        default = True,
    )

    fileNameRegex: bpy.props.StringProperty(
        name = "Blacklist Regex",
        description = "Regex expression that if matched with your file name, it will not be displayed",
        default = "",
    )

    fileNameFallback: bpy.props.StringProperty(
        name = "Fallback Name",
        description = "The name the display will be set to if blacklist is matched",
        default = "untitled",
    )
    
    detailsCustomText: bpy.props.StringProperty(
        name = "Custom",
        description = "Your custom text goes here. 2-128 characters",
        default = "",
        maxlen = 128,
    )
    
    displayFrames: bpy.props.BoolProperty(
        name = "Frame Range",
        description = "Displays range of currently rendering frames (ex. 'Frame 1 of 100')",
        default = True,
    )
    
    # STATE
    enableState: bpy.props.BoolProperty(
        name = "Enabled",
        description = "Enables 'state' property. This is the middle piece of text shown in the presence",
        default = True,
    )
    
    stateType: bpy.props.EnumProperty(
        name = "Display",
        items = (
            ("anim", "Frames Animated", "Displays the frame number that holds the last keyframe from all given actions"),
            ("poly", "Polygon Count", "Display the total amount of objects in the current scene"),
            ("bone", "Bone Count", "Display the total amount of armature bones in the current scene"),
            ("mat", "Material Count", "Display the total amount of materials in the current scene"),
            ("obj", "Object Count", "Display the total amount of objects in the current scene"),
            ("scene", "Current Scene", "Returns the name of the current scene"),
            ("active", "Active Object", "Display the name of the curent active object selected. If none is seleced then this will return nothing"),
            ("frame", "Current Frame", "Display the current frame being viewed in the timeline. The text will also change if you are playing back an animation"),
            ("size", "File Size", "Displays the file size of your current project file. If your project is not saved, nothing will display"),
            ("custom", "Custom", "A string that will display in the 'details' property. Two characters or longer"),
            ("compact", "Compact Telemetry", "Shows Blender version, mode and polygon count or render progress"),
        ),
        default = "compact",
    )

    stateCustomText: bpy.props.StringProperty(
        name = "Custom",
        description = "Your custom text goes here. 2-128 characters",
        default = "",
        maxlen = 128,
    )

    stateCycle: bpy.props.BoolProperty(
        name = "Cycle",
        description = "Cycle thru all available types",
        default = False,
    )

    stateCycleEvery: bpy.props.IntProperty(
        name = "Cycle Every",
        description = "Cycle to the next type every x seconds",
        default = 10,
        min = 1,
        max = 999
    )
    
    # TIME ELAPSED
    enableTime: bpy.props.BoolProperty(
        name = "Enabled",
        description = "Displays the total amount of time elapsed since the plugin was enabled",
        default = True,
    )
    
    resetTimer: bpy.props.BoolProperty(
        name = "Reset On Render",
        description = "While enabled, the elapsed time will reset when a render begins",
        default = True,
    )

    useCustomLargeIcon: bpy.props.BoolProperty(name="Custom Large Icon", default=True)
    customLargeIconUrl: bpy.props.StringProperty(
        name="Large Image URL", description="Direct GIF, WebP or PNG URLs separated by |", default='https://raw.githubusercontent.com/jekiccen14-alt/blendpresence-assets/main/blender_cozy_night.gif',
    )
    useRenderLargeIcon: bpy.props.BoolProperty(name="Custom Large Icon While Rendering", default=True)
    renderLargeIconUrl: bpy.props.StringProperty(
        name="Render Image URL", description="Direct image URLs to use while rendering, separated by |", default='https://raw.githubusercontent.com/jekiccen14-alt/blendpresence-assets/main/blender_cozy_render.gif',
    )
    useCustomSmallIcon: bpy.props.BoolProperty(name="Custom Small Icon", default=True)
    customSmallIconUrl: bpy.props.StringProperty(
        name="Small Image URL", description="Direct GIF, WebP or PNG URLs separated by |", default='https://raw.githubusercontent.com/jekiccen14-alt/blendpresence-assets/main/blender_badge_3d.gif',
    )
    imageCycleInterval: bpy.props.IntProperty(
        name="Image Interval",
        description="Seconds between image URLs when several are separated by |",
        default=15, min=5, max=300,
    )

    enableTextAnim: bpy.props.BoolProperty(name="Enable Text Animation", default=False)
    textAnimTarget: bpy.props.EnumProperty(
        name="Target",
        items=(
            ("state", "State", "Animate the State field"),
            ("details", "Details", "Animate the Details field"),
            ("both", "Both", "Animate both presence fields"),
        ),
        default="state",
    )
    textAnimStyle: bpy.props.EnumProperty(
        name="Style",
        items=(
            ("bar", "Progress Bar", "Move a highlight through a five-position bar"),
            ("dots", "Loading Dots", "Cycle one to three trailing dots"),
            ("spinner", "Spinner", "Rotate a symbol before the text"),
            ("custom_frames", "Custom Frames", "Cycle through custom strings separated by |"),
        ),
        default="bar",
    )
    textAnimCustomFrames: bpy.props.StringProperty(
        name="Frames",
        description="Text frames separated by |",
        default="Modeling in Blender | Sculpting Details | Texturing & Shading | Polishing 3D",
    )
    textAnimInterval: bpy.props.IntProperty(
        name="Text Interval",
        description="Seconds between text frames. Allow about 15 seconds per Discord RPC update",
        default=15, min=5, max=120,
    )

    # INTERFACE
    def draw(self, context):
        prefs = bpy.context.preferences.addons[__name__].preferences

        status = self.layout.row(align=True)
        status.operator(BLENDPRESENCE_OT_refresh_presence.bl_idname, icon="FILE_REFRESH")
        status.label(text="Connected" if bpi.connected else "Disconnected")
        for field in ("details", "state"):
            value = ((bpi.lastPayload or {}).get(field) or "").strip()
            preview = value if len(value) <= 56 else value[:55].rstrip() + "…"
            self.layout.label(text=f"{field.title()}  {preview or '—'}")

        layoutTop = self.layout.row()
        
        # Core
        layoutTop.prop(self, "generalEnable")
        
        if prefs.generalEnable:
            layoutTop.prop(self, "generalUpdate")

            images = self.layout.box()
            images.label(text="Animated / Custom Images (GIF / URL)", icon="IMAGE_DATA")
            for toggle, field in (
                ("useCustomLargeIcon", "customLargeIconUrl"),
                ("useRenderLargeIcon", "renderLargeIconUrl"),
                ("useCustomSmallIcon", "customSmallIconUrl"),
            ):
                images.prop(self, toggle)
                if getattr(prefs, toggle):
                    images.prop(self, field)
                    value = getattr(prefs, field)
                    if not imageUrls(value):
                        images.label(text="Enter a direct HTTP(S) image URL to override the icon", icon="INFO")
                    elif any(not evalCustomUrl(url, image=True) for url in value.split("|") if url.strip()):
                        images.label(text="Invalid links in this list are skipped", icon="INFO")
            images.prop(self, "imageCycleInterval")

            animation = self.layout.box()
            animation.label(text="Text Animation", icon="TIME")
            animation.prop(self, "enableTextAnim")
            if prefs.enableTextAnim:
                animation.prop(self, "textAnimTarget")
                animation.prop(self, "textAnimStyle")
                if prefs.textAnimStyle == "custom_frames":
                    animation.prop(self, "textAnimCustomFrames")
                animation.prop(self, "textAnimInterval")

            layout = self.layout.row()
            colLeft = layout.column()
            colRight = layout.column()
            
            # Large Icon Tooltip
            boxLrg = colLeft.box()
            boxLrg.label(text="Large Icon Tooltip", icon="BLENDER")
            boxLrg.prop(self, "displayEngine")
            boxLrg.prop(self, "displayVersion")
            boxLrg.prop(self, "displayGPU")

            # Small Icon Tooltip
            boxSml = boxLrg.box()
            boxSml.label(text="Small Icon", icon="PROP_CON")
            boxSmlView = boxSml.row().box()
            boxSmlView.label(text="Viewport", icon="VIEW3D")
            boxSmlView.prop(self, "displaySmallIcon")
            if prefs.displaySmallIcon:
                boxSmlView.prop(self, "iconSet")
            boxSmlRender = boxSml.row().box()
            boxSmlRender.label(text="Rendering", icon="RENDER_STILL")
            boxSmlRender.prop(self, "displayRenderStats")
            
            # Buttons
            boxBtn = colLeft.box()
            boxBtn.label(text="Buttons", icon="SEQ_STRIP_DUPLICATE")
            boxBtn.prop(self, "displayBtn1")
            if prefs.displayBtn1:
                boxBtn.prop(self, "button1Label")
                boxBtn.prop(self, "button1Url")
            boxBtn.prop(self, "displayBtn2")
            if prefs.displayBtn2:
                boxBtn.prop(self, "button2Label")
                boxBtn.prop(self, "button2Url")
            
            # Details Text (Top)
            boxDts = colRight.box()
            boxDts.label(text="Details", icon="ALIGN_TOP")
            boxDts.prop(self, "enableDetails")
            if prefs.enableDetails:
                boxDtsSettings = boxDts.row().box()
                boxDtsSettings.prop(self, "detailsType")
                if prefs.detailsType == "custom":
                    boxDtsSettings.prop(self, "detailsCustomText")
                if prefs.detailsType == "literal":
                    brow = boxDtsSettings.row()
                    brow.prop(self, "displayFileName")
                    brow.prop(self, "displayDotBlend")
                    if prefs.displayFileName:
                        boxDtsSettings.prop(self, "fileNameRegex")
                        boxDtsSettings.prop(self, "fileNameFallback")
                    
            
            # State Text (Middle)
            boxSt = colRight.box()
            boxSt.label(text="State", icon="ALIGN_MIDDLE")
            boxSt.prop(self, "enableState")
            
            if prefs.enableState:
                boxStViewSettings = boxSt.row().box()
                boxStViewSettings.label(text="Viewport", icon="VIEW3D")
                boxStViewSettings.prop(self, "stateType")
                
                if prefs.stateType == "custom":
                    boxStViewSettings.prop(self, "stateCustomText")

                boxStViewSettings.prop(self, "stateCycle")
                if prefs.stateCycle:
                    boxStViewSettings.prop(self, "stateCycleEvery")

                boxStViewSettings = boxSt.row().box()
                boxStViewSettings.label(text="Rendering", icon="RENDER_STILL")
                boxStViewSettings.prop(self, "displayFrames")

            # Time Elapsed (Bottom)
            boxTm = colRight.box()
            boxTm.label(text="Time Elapsed", icon="ALIGN_BOTTOM")
            boxTm.prop(self, "enableTime")

            if prefs.enableTime:
                boxTmSettings = boxTm.column()
                boxTmSettings.prop(self, "resetTimer")

# REGISTRATION
CLASSES = (blendPresence, BLENDPRESENCE_OT_refresh_presence)
RENDER_HANDLERS = (
    (bpy.app.handlers.render_init, startRenderJobHandler),
    (bpy.app.handlers.render_complete, endRenderJobHandler),
    (bpy.app.handlers.render_cancel, endRenderJobHandler),
    (bpy.app.handlers.render_post, postRenderHandler),
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpi.startTime = time.time()
    bpi.cycle_iter = 0
    bpi.cycle_time = bpi.startTime
    bpi.animationStart = time.monotonic()
    if bpy.context.preferences.addons[__name__].preferences.generalEnable:
        bpi.connected = connectRPC()
    for handlers, callback in RENDER_HANDLERS:
        if callback not in handlers:
            handlers.append(callback)
    if not bpy.app.timers.is_registered(updatePresenceTimer):
        bpy.app.timers.register(updatePresenceTimer, first_interval=1.0, persistent=True)
    atexit.register(disconnectRPC)


def unregister():
    if bpy.app.timers.is_registered(updatePresenceTimer):
        bpy.app.timers.unregister(updatePresenceTimer)
    for handlers, callback in RENDER_HANDLERS:
        if callback in handlers:
            handlers.remove(callback)
    atexit.unregister(disconnectRPC)
    if bpi.connected:
        disconnectRPC()
    bpi.isRendering = False
    bpi.renderedFrames = 0
    bpi.renderStartFrame = None
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
