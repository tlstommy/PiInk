import urllib.request
import os,sys,time,random,threading,datetime,importlib,subprocess
from flask import Flask, flash, request, render_template,jsonify
from werkzeug.utils import secure_filename
from flask import send_from_directory
from PIL import Image, ImageOps
import json
from inky.auto import auto
import RPi.GPIO as GPIO
import generateInfo

# Gpio button pins from top to bottom

#5 == info
#6 == rotate clockwise
#16 == rotate counterclockwise
#24 == currently unused

BUTTONS = [5, 6, 16, 24]
CURRENT_MODE = "SINGLE"

CURRENT_IMAGE = None

#Set up RPi.GPIO
GPIO.setmode(GPIO.BCM)
GPIO.setup(BUTTONS, GPIO.IN, pull_up_down=GPIO.PUD_UP)

# Get the current path (absolute, so it works no matter where the script is started from)
PATH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
print(PATH)
UPLOAD_FOLDER = os.path.join(PATH,"img")
ALBUM_FOLDER = os.path.join(PATH,"album")
SETTINGS_FILE = os.path.join(PATH,"config","settings.json")
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg','webp'}
TEMP_NAME = "upload.tmp"
DEFAULT_PHOTO_INTERVAL = 30
print(ALLOWED_EXTENSIONS)

# config/piink.json holds options that are edited by hand (the web UI only writes settings.json)
CONFIG_FILE = os.path.join(PATH,"config","piink.json")
DEFAULT_CONFIG = {
    # largest image (in MB) that can be uploaded or downloaded from a link, 0 = no limit
    "max_image_mb": 50,
    # display used when the Inky board can't be detected automatically, see FALLBACK_DISPLAYS
    "fallback_display": "impression_5.7",
    # port the web UI is served on
    "port": 80,
}

# display name -> (inky module, resolution)
FALLBACK_DISPLAYS = {
    "impression_4": ("inky.inky_uc8159", (640, 400)),
    "impression_5.7": ("inky.inky_uc8159", (600, 448)),
    "impression_7.3": ("inky.inky_ac073tc1a", (800, 480)),
    "spectra_4": ("inky.inky_e640", (600, 400)),
    "spectra_7.3": ("inky.inky_e673", (800, 480)),
    "spectra_13.3": ("inky.inky_el133uf1", (1600, 1200)),
}

def loadConfig():
    config = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE) as f:
            config.update(json.load(f))
    except FileNotFoundError:
        #write out the defaults so there is a file to edit
        try:
            with open(CONFIG_FILE, "w") as f:
                json.dump(DEFAULT_CONFIG, f, indent=4)
        except OSError as e:
            print(f"Could not create {CONFIG_FILE}: {e}")
    except (OSError, ValueError) as e:
        print(f"Could not read {CONFIG_FILE}, using defaults: {e}")
    return config

CONFIG = loadConfig()
try:
    MAX_IMAGE_MB = float(CONFIG["max_image_mb"])
except (TypeError, ValueError):
    print(f"Invalid max_image_mb {CONFIG['max_image_mb']!r} in {CONFIG_FILE}, using {DEFAULT_CONFIG['max_image_mb']}")
    MAX_IMAGE_MB = DEFAULT_CONFIG["max_image_mb"]
MAX_IMAGE_BYTES = int(MAX_IMAGE_MB * 1024 * 1024) if MAX_IMAGE_MB > 0 else None
print(f"Max image size: {MAX_IMAGE_MB:g} MB" if MAX_IMAGE_BYTES else "Max image size: no limit")
try:
    PORT = int(CONFIG["port"])
except (TypeError, ValueError):
    print(f"Invalid port {CONFIG['port']!r} in {CONFIG_FILE}, using {DEFAULT_CONFIG['port']}")
    PORT = DEFAULT_CONFIG["port"]

# Create the image folders if they do not exist
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(ALBUM_FOLDER, exist_ok=True)

def setupDisplay():
    #detect the display from its EEPROM, never prompt (there is no one to answer when running as a service)
    try:
        return auto(ask_user=False, verbose=True)
    except RuntimeError as e:
        name = CONFIG.get("fallback_display")
        if name not in FALLBACK_DISPLAYS:
            print(f"Unknown fallback_display {name!r} in {CONFIG_FILE}, valid options: {', '.join(FALLBACK_DISPLAYS)}")
            name = DEFAULT_CONFIG["fallback_display"]
        moduleName, resolution = FALLBACK_DISPLAYS[name]
        print(f"Display detection failed ({e}), using fallback_display {name!r}")
        try:
            displayModule = importlib.import_module(moduleName)
        except ImportError:
            raise RuntimeError(f"fallback_display {name!r} is not supported by the installed inky library, update it or pick another display") from e
        return displayModule.Inky(resolution=resolution)

#setup eink display and border
inky_display = setupDisplay()
inky_display.set_border(inky_display.BLACK)

# the web UI, the album slideshow and the GPIO button callbacks run on different threads, so serialize display/image access
displayLock = threading.RLock()

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['ALBUM_FOLDER'] = ALBUM_FOLDER
# rejects uploads over the size limit before they are saved
app.config['MAX_CONTENT_LENGTH'] = MAX_IMAGE_BYTES

@app.errorhandler(413)
def fileTooLarge(e):
    message = f"Error: Image is larger than the {MAX_IMAGE_MB:g} MB limit!"
    #don't touch request.form here, parsing the oversized body would raise the same error again
    if request.path == "/upload":
        return jsonify({"error": f"Error: The upload is larger than the {MAX_IMAGE_MB:g} MB limit, try fewer images at once!"}), 413
    if "text/html" not in request.headers.get("Accept", ""):
        #API call like cURL
        return message, 413
    flash(message)
    return renderMain(), 413



#handles button presses
def handleButton(pin):
    try:
        #top button
        if(pin == 5):
            print("--A-- Pressed: Show PiInk info")
            with displayLock:
                generateInfo.infoGen(inky_display.width,inky_display.height,PORT)
                #update the eink display
                updateEink("infoImage.png",0,False,UPLOAD_FOLDER)
        elif(pin == 6):
            print("--B-- Pressed: Rotate image clockwise")
            rotateImage(-90)
        elif(pin == 16):
            print("--C-- Pressed: Rotate image counter clockwise")
            rotateImage(90)
    except Exception as e:
        print(f"Error handling button {pin}: {e}")

def allowed_file(filename):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def verifyUpload(file):
    #make sure an uploaded file really is an image, returns its format
    with Image.open(file.stream) as img:
        imageFormat = img.format
        img.verify()
    file.stream.seek(0)
    return imageFormat

def imageFilename(baseName,imageFormat):
    #name the file after its real format so it can be re-saved when rotating
    extension = {"JPEG":"jpg","MPO":"jpg"}.get((imageFormat or "PNG").upper(), (imageFormat or "png").lower())
    stem, oldExtension = os.path.splitext(baseName)
    if oldExtension.lower().lstrip(".") not in ALLOWED_EXTENSIONS | {"gif","bmp","tif","tiff"}:
        stem = baseName
    stem = stem[-100:] or "image"
    return f"{stem}.{extension}"

def removeTemp():
    tempPath = os.path.join(UPLOAD_FOLDER, TEMP_NAME)
    if os.path.exists(tempPath):
        os.remove(tempPath)

def downloadImage(url,destination):
    #some image hosts reject python's default user agent, and a stuck or huge download shouldn't hang or fill the SD card
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (PiInk picture frame)"})
    with urllib.request.urlopen(req, timeout=30) as response, open(destination, "wb") as out:
        total = 0
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if MAX_IMAGE_BYTES and total > MAX_IMAGE_BYTES:
                raise ValueError("Image is too large")
            out.write(chunk)

def clearFolder(folder,keep=()):
    for filename in os.listdir(folder):
        fp = os.path.join(folder, filename)
        if filename not in keep and os.path.isfile(fp):
            os.remove(fp)

def showSingleImage(filename):
    #single mode image changed, stop the album from replacing it
    setMode("single")
    orientation,adjustAR = getDisplaySettings()
    updateEink(filename,orientation,adjustAR,UPLOAD_FOLDER)


def loadSettings():
    horizontalOrient = ""
    verticalOrient = ""
    try:
        with open(SETTINGS_FILE) as jsonFile:
            settingsData = json.load(jsonFile)
    except (OSError, ValueError):
        #missing or corrupt settings file, write the defaults
        settingsData = {"frame_mode":"album","orientation":"Horizontal","adjust_aspect_ratio":"checked","photo_interval":DEFAULT_PHOTO_INTERVAL}
        saveSettings("checked","","checked","album",DEFAULT_PHOTO_INTERVAL)
    if settingsData.get("orientation") == "Horizontal":
        horizontalOrient = "checked"
        verticalOrient = ""
    else:
        verticalOrient = "checked"
        horizontalOrient = ""
    arSetting = "checked" if settingsData.get("adjust_aspect_ratio") == "checked" else ""
    frameMode = "album" if settingsData.get("frame_mode") == "album" else "single"
    try:
        photoInterval = max(1, int(settingsData.get("photo_interval")))
    except (TypeError, ValueError):
        photoInterval = DEFAULT_PHOTO_INTERVAL
    return arSetting,frameMode,horizontalOrient,verticalOrient,photoInterval

def saveSettings(orientationHorizontal,orientationVertical,adjustAR,frameMode,photo_interval):
    if orientationHorizontal == "checked":
        orientationSetting = "Horizontal"
    else:
        orientationSetting = "Vertical"
    jsonStr = {
        "frame_mode":frameMode,
        "orientation":orientationSetting,
        "adjust_aspect_ratio":adjustAR,
        "photo_interval":photo_interval,
    }
    os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
    with open(SETTINGS_FILE, "w") as f:
        json.dump(jsonStr, f)

def getDisplaySettings():
    #returns (orientation, adjustAR) from the saved settings
    arSwitchCheck,_,horizontalOrientationRadioCheck,_,_ = loadSettings()
    orientation = 0 if horizontalOrientationRadioCheck == "checked" else 1
    adjustAR = arSwitchCheck == "checked"
    return orientation,adjustAR

def renderMain():
    arSwitchCheck,modeSwitchCheck,horizontalOrientationRadioCheck,verticalOrientationRadioCheck,albumSwitchInterval = loadSettings()
    return render_template('main.html',horizontalOrientationRadioCheck=horizontalOrientationRadioCheck,verticalOrientationRadioCheck=verticalOrientationRadioCheck,arSwitchCheck=arSwitchCheck,modeSwitchCheck="checked" if modeSwitchCheck == "album" else "",photoSwitchInterval=albumSwitchInterval)

def updateEink(filename,orientation,adjustAR,folder):
    with displayLock:
        with Image.open(os.path.join(folder,filename)) as img:
            #apply the camera's EXIF rotation so phone photos are not sideways
            img = ImageOps.exif_transpose(img)

            #do image transforms
            img = changeOrientation(img,orientation)
            img = adjustAspectRatio(img,adjustAR)

            # Display the image
            inky_display.set_image(img)
            inky_display.show()

def getCurrentImage(formType=None):
    #returns (folder, filename) of the image the given form (or the current mode) is showing
    albumImage = formType == "album_file_form" or (formType is None and CURRENT_MODE == "SHUFFLE")
    if albumImage:
        if CURRENT_IMAGE and os.path.isfile(os.path.join(ALBUM_FOLDER,CURRENT_IMAGE)):
            return ALBUM_FOLDER,CURRENT_IMAGE
        return ALBUM_FOLDER,None
    images = sorted(f for f in os.listdir(UPLOAD_FOLDER) if os.path.isfile(os.path.join(UPLOAD_FOLDER,f)) and f != TEMP_NAME and not f.startswith("."))
    return UPLOAD_FOLDER,(images[0] if images else None)

#clear the screen to prevent ghosting
def clearScreen(formType=None):
    print("running ghost clear")
    with displayLock:
        img = Image.new(mode="RGB", size=(inky_display.width, inky_display.height),color=(255,255,255))
        inky_display.set_image(img)
        inky_display.show()
        folder,currentFile = getCurrentImage(formType)
        if currentFile:
            orientation,adjustAR = getDisplaySettings()
            updateEink(currentFile,orientation,adjustAR,folder)



def changeOrientation(img,orientation):
    # 0 = horizontal
    # 1 = portrait
    if orientation == 1:
        img = img.rotate(90, expand=True)
    return img

def toRGB(img):
    #flatten transparent images onto white instead of letting transparent areas turn black
    if img.mode in ("RGBA","LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        background = Image.new("RGB", img.size, (255,255,255))
        background.paste(img, mask=img.split()[3])
        return background
    return img.convert("RGB")

def adjustAspectRatio(img,adjustARBool):
    if adjustARBool:
        w = inky_display.width
        h = inky_display.height
        ratioWidth = w / img.width
        ratioHeight = h / img.height
        if ratioWidth < ratioHeight:
            # It must be fixed by width
            resizedWidth = w
            resizedHeight = round(ratioWidth * img.height)
        else:
            # Fixed by height
            resizedWidth = round(ratioHeight * img.width)
            resizedHeight = h
        imgResized = toRGB(img).resize((resizedWidth, resizedHeight), Image.LANCZOS)
        background = Image.new('RGB', (w, h), (0, 0, 0))

        #offset image for background and paste the image
        offset = (round((w - resizedWidth) / 2), round((h - resizedHeight) / 2))
        background.paste(imgResized, offset)
        img = background
    else:
        img = toRGB(img).resize(inky_display.resolution)
    return img

def deleteImage():
    clearFolder(UPLOAD_FOLDER)

def rotateImage(deg,formType=None):
    #formType picks the single or album image from the web UI, the GPIO buttons rotate whatever the current mode shows
    with displayLock:
        folder,currentFile = getCurrentImage(formType)
        if currentFile is None:
            print("No image to rotate")
            return
        imagePath = os.path.join(folder,currentFile)
        with Image.open(imagePath) as img:
            #save in the image's real format, the file name may not have a usable extension
            saveFormat = {"MPO":"JPEG"}.get(img.format, img.format) or "PNG"
            #bake in any EXIF rotation first so it is not applied twice, then rotate by degrees
            img = ImageOps.exif_transpose(img)
            img = img.rotate(deg, Image.NEAREST,expand=1)
        if saveFormat == "JPEG":
            img.save(imagePath, format=saveFormat, quality=95)
        else:
            img.save(imagePath, format=saveFormat)
        orientation,adjustAR = getDisplaySettings()
        updateEink(currentFile,orientation,adjustAR,folder)


#album stuff---

def albumImages():
    return sorted(f for f in os.listdir(ALBUM_FOLDER) if os.path.isfile(os.path.join(ALBUM_FOLDER,f)) and not f.startswith("."))

def shuffleAlbum(onlyInAlbumMode=False):
    global CURRENT_IMAGE
    with displayLock:
        #the slideshow may have waited on the lock while a single image was uploaded, don't draw over it
        if onlyInAlbumMode and CURRENT_MODE != "SHUFFLE":
            return
        files = albumImages()
        if files:
            #avoid showing the same picture twice in a row when there is a choice
            choices = [f for f in files if f != CURRENT_IMAGE] or files
            CURRENT_IMAGE = random.choice(choices)
            orientation,adjustAR = getDisplaySettings()
            updateEink(CURRENT_IMAGE, orientation, adjustAR, ALBUM_FOLDER)

# set to wake the album thread early (mode changed)
albumWake = threading.Event()

def album_mode():
    #one long running thread, it shows a new picture every photo interval while in album mode
    while True:
        albumWake.clear()
        if CURRENT_MODE == "SHUFFLE":
            print("loading new picture..")
            try:
                shuffleAlbum(onlyInAlbumMode=True)
            except Exception as e:
                print(f"Error showing album image: {e}")
            interval = loadSettings()[4]
            print(f"[{datetime.datetime.now()}] sleeping {interval} min...")
            albumWake.wait(interval * 60)  # Interval in minutes
        else:
            albumWake.wait()

def setMode(newMode):
    #switch between "single" and "album" mode and save it
    global CURRENT_MODE
    newMode = "album" if newMode == "album" else "single"
    previousMode = CURRENT_MODE
    CURRENT_MODE = "SHUFFLE" if newMode == "album" else "SINGLE"
    adjustAR, savedMode, horizontalOrientationRadioCheck, verticalOrientationRadioCheck,photoSwitchInterval = loadSettings()
    if savedMode != newMode:
        saveSettings(horizontalOrientationRadioCheck, verticalOrientationRadioCheck, adjustAR, newMode, photoSwitchInterval)
    if previousMode != CURRENT_MODE:
        albumWake.set()


def restartPiInk():
    #give the browser a moment to get the response first
    time.sleep(1)
    if os.environ.get("INVOCATION_ID"):
        #running as the systemd service, let systemd restart it (allowed by /etc/sudoers.d/piink)
        result = subprocess.run(["sudo", "-n", "systemctl", "restart", "--no-block", "piink.service"], capture_output=True, text=True)
        if result.returncode == 0:
            return
        #exit and let systemd start a fresh process (Restart=always)
        print(f"Could not restart the PiInk service ({result.stderr.strip()}), exiting so systemd restarts it")
        sys.stdout.flush()
        os._exit(1)
    #started by hand: release the buttons and replace this process with a fresh one
    print("Restarting the PiInk webserver process")
    sys.stdout.flush()
    try:
        GPIO.cleanup()
    except Exception:
        pass
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])


@app.route('/', methods=['GET', 'POST'])
def upload_file():
    print("req ",request.files)

    if request.method == 'POST':

        #get the form type and the button that was pressed
        formType = request.form.get('form_type')
        submitAction = request.form.get("submit")

        #album form upload without javascript
        if formType == "album_file_form" and submitAction == "Upload Image":
            saved,rejected = saveAlbumFiles(request.files.getlist('file'))
            if rejected:
                flash(f"Error: Could not add {', '.join(rejected)} to the album!")
            return renderMain()

        #upload via file or link from the web UI, or an api call like cURL 'curl -X POST -F "file=@image.png" piink.local'
        #(the settings buttons share a form with the file input, so only treat this as an upload when it really is one)
        if submitAction == "Upload Image" or (submitAction is None and formType is None and 'file' in request.files):
            file = request.files.get('file')
            if file and file.filename:
                if not allowed_file(file.filename):
                    if submitAction is None:
                        return "Unsupported file type", 400
                    flash("Error: Unsupported file type!")
                    return renderMain()
                try:
                    #check the upload before it replaces the current image
                    filename = imageFilename(secure_filename(file.filename),verifyUpload(file))
                    with displayLock:
                        deleteImage()
                        file.save(os.path.join(UPLOAD_FOLDER, filename))
                        #update the eink display
                        showSingleImage(filename)
                except Exception as e:
                    print(f"Error loading uploaded image: {e}")
                    if submitAction is None:
                        return "Invalid image file", 400
                    flash("Error: Unsupported Media or Invalid Image!")
                    return renderMain()
                if submitAction is None:
                    return "File uploaded successfully", 200
            else:
                imageLink = request.form.get("text","").strip()
                print(imageLink)
                if not imageLink.lower().startswith(("http://","https://")):
                    flash("Error: Unsupported Media or Invalid Link!")
                    return renderMain()
                baseName = secure_filename(imageLink.split("?")[0].replace(":","").replace("/",""))
                tempPath = os.path.join(UPLOAD_FOLDER, TEMP_NAME)
                try:
                    #grab the url and download it before removing the current image
                    downloadImage(imageLink,tempPath)
                    with Image.open(tempPath) as img:
                        imageFormat = img.format
                        img.verify()
                    filename = imageFilename(baseName,imageFormat)
                    with displayLock:
                        clearFolder(UPLOAD_FOLDER,keep=(TEMP_NAME,))
                        os.replace(tempPath, os.path.join(UPLOAD_FOLDER, filename))
                        showSingleImage(filename)
                except Exception as e:
                    print(f"Error loading image link: {e}")
                    removeTemp()
                    #flash error message
                    flash("Error: Unsupported Media or Invalid Link!")
                    return renderMain()

        #other button funcs
        #restart the PiInk service (older pages may still send 'Reboot')
        if submitAction in ('Restart PiInk', 'Reboot'):
            print("restarting PiInk")
            threading.Thread(target=restartPiInk, daemon=True).start()
            flash("Restarting PiInk, refresh this page in a few seconds.", "info")
            return renderMain()

        #shutdown
        if submitAction == 'Shutdown':
            print("shutdown")
            os.system("sudo -n shutdown -h now")


        #rotate clockwise
        if submitAction == 'rotateImage':
            print("rotating image")
            rotateImage(-90, formType)

        #ghosting clears
        if submitAction == 'clearGhost':
            print("ghosting clear call!")
            clearScreen(formType)


        #album shuffle
        if submitAction == 'Shuffle':
            shuffleAlbum()

        #save frame settings
        if submitAction == 'Save Settings':
            arSwitchCheck,modeSwitchCheck,_,_,albumSwitchInterval = loadSettings()
            if(request.form.get("frame_orientation") == "Horizontal Orientation"):
                horizontalOrientationRadioCheck = "checked"
                verticalOrientationRadioCheck = ""
            else:
                horizontalOrientationRadioCheck = ""
                verticalOrientationRadioCheck = "checked"
            arSwitchCheck = "checked" if request.form.get("adjust_ar") == "true" else ""

            #only the album form has the interval field
            if "album_interval" in request.form:
                try:
                    albumSwitchInterval = max(1, int(request.form["album_interval"]))
                except ValueError:
                    albumSwitchInterval = DEFAULT_PHOTO_INTERVAL

            saveSettings(horizontalOrientationRadioCheck,verticalOrientationRadioCheck,arSwitchCheck,modeSwitchCheck,albumSwitchInterval)
    return renderMain()


@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'],filename)

#mode getting route
@app.route('/get_mode', methods=['GET'])
def get_mode():
    _, modeSwitchCheck, _, _, _ = loadSettings()
    return jsonify({"mode": modeSwitchCheck})

#mode setting route
@app.route('/set_mode', methods=['POST'])
def set_mode():
    newMode = request.form.get('mode')
    print("set_mode new mode: ",newMode)
    if newMode not in ("album","single"):
        return jsonify({"error": "Invalid mode"}), 400
    setMode(newMode)
    return jsonify({"success": True})

#file list
@app.route('/files', methods=['GET'])
def listFiles():
    return jsonify(albumImages())

@app.route('/file-preview/<filename>')
def previewFile(filename):
    return send_from_directory(app.config['ALBUM_FOLDER'], filename)

@app.route('/file/delete', methods=['POST'])
def deleteFilesFromAlbum():
    global CURRENT_IMAGE
    filename = request.form.get('filename','')
    print("Filename to delete:", filename)

    #only plain file names inside the album folder can be deleted
    if not filename or filename != os.path.basename(filename) or filename.startswith(".") or "\\" in filename:
        return jsonify({"error": "Invalid file name"}), 400
    file_path = os.path.join(ALBUM_FOLDER, filename)
    if os.path.isfile(file_path):
        with displayLock:
            os.remove(file_path)
            if CURRENT_IMAGE == filename:
                CURRENT_IMAGE = None
        return jsonify({"success": True})
    else:
        print("File not found:", file_path)
        return jsonify({"error": "File not found"}), 404

def uniqueFilename(folder,filename):
    #different uploads can end up with the same safe name (e.g. non-latin names), don't overwrite album images
    stem, extension = os.path.splitext(filename)
    candidate = filename
    counter = 1
    while os.path.exists(os.path.join(folder, candidate)):
        candidate = f"{stem}-{counter}{extension}"
        counter += 1
    return candidate

def saveAlbumFiles(files):
    saved = []
    rejected = []
    for file in files:
        if not file or not file.filename:
            continue
        try:
            if not allowed_file(file.filename):
                raise ValueError("unsupported file type")
            filename = uniqueFilename(ALBUM_FOLDER, imageFilename(secure_filename(file.filename),verifyUpload(file)))
            file.save(os.path.join(ALBUM_FOLDER, filename))
            saved.append(filename)
        except Exception as e:
            print(f"Rejected album upload {file.filename}: {e}")
            rejected.append(file.filename)
    return saved,rejected

#upload image to album
@app.route('/upload', methods=['POST'])
def uploadToAlbum():
    print("Upload to album")
    saved,rejected = saveAlbumFiles(request.files.getlist('file'))
    if rejected:
        return jsonify({"success": bool(saved), "saved": saved, "rejected": rejected, "error": f"Could not add {', '.join(rejected)} to the album."}), (200 if saved else 400)
    return jsonify({"success": True, "saved": saved})

_,currentMode,_,_,_ = loadSettings()

print("Frame Mode: ",currentMode)

if currentMode == "album":
    CURRENT_MODE = "SHUFFLE"
else:
    CURRENT_MODE = "SINGLE"


#run button checks on gpio
for pin in BUTTONS:
    try:
        GPIO.add_event_detect(pin, GPIO.FALLING, handleButton, bouncetime=250)
    except RuntimeError as e:
        #don't take the whole web UI down if edge detection is unavailable
        print(f"Warning: could not enable button on GPIO {pin}: {e}")

if __name__ == '__main__':
    app.secret_key = os.urandom(24)
    threading.Thread(target=album_mode, daemon=True).start()
    app.run(host="0.0.0.0",port=PORT)
