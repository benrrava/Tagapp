#
# Add gradle options for CameraX
#
from pythonforandroid.recipe import  info
from os.path import dirname, join, exists

def before_apk_build(toolchain):
    unprocessed_args = toolchain.args.unknown_args
    _add_tag_file_provider(unprocessed_args)
    _use_shared_debug_key()

    if '--enable-androidx' not in unprocessed_args:
        unprocessed_args.append('--enable-androidx')
        info('Camerax Provider: Add android.enable_androidx = True')

    if 'CAMERA' not in unprocessed_args:
        unprocessed_args.append('--permission')
        unprocessed_args.append('CAMERA')
        info('Camerax Provider: Add android.permissions = CAMERA')

    if 'RECORD_AUDIO' not in unprocessed_args:
        unprocessed_args.append('--permission')
        unprocessed_args.append('RECORD_AUDIO')
        info('Camerax Provider: Add android.permissions = RECORD_AUDIO')
        
    # Check the current versions of these camera Gradle dependencies here:
    #https://developer.android.com/jetpack/androidx/releases/camera#dependencies
    # and the other packages at https://mvnrepository.com/
    required_depends = ['androidx.camera:camera-core:1.2.1',
                        'androidx.camera:camera-camera2:1.2.1',
                        'androidx.camera:camera-lifecycle:1.2.1',
                        'androidx.lifecycle:lifecycle-process:2.5.1',  
                        'androidx.core:core:1.9.0']    
    existing_depends = []
    read_next = False
    for ua in unprocessed_args:
        if read_next:
            existing_depends.append(ua)
            read_next = False
        if ua == '--depend':
            read_next = True
            
    message = False
    for rd in required_depends:
        name, version = rd.rsplit(':',1)
        found = False
        for ed in existing_depends:
            if name in ed:
                found = True
                break
        if not found:
            unprocessed_args.append('--depend')
            unprocessed_args.append('{}:{}'.format(name,version))
            message = True
    if message:
        info('Camerax Provider: Add android.gradle_dependencies reqired ' +\
             'for CameraX')
        
    # Add the Java source
    camerax_java = join(dirname(__file__), 'camerax_src')
    if exists(camerax_java):
        unprocessed_args.append('--add-source')
        unprocessed_args.append(camerax_java)
        info('Camerax Provider: Add android.add_src = ' +\
             './camerax_provider/camerax_src')











def after_apk_build(toolchain):
    """python-for-android 2024.01 can't declare a foregroundServiceType on a service. Without
    android:foregroundServiceType="microphone", Android 11+ hands the TAG service a SILENT microphone
    (AudioRecord returns zeros), so voice chat sends nothing. Patch the generated manifest here."""
    import re
    for path in ('src/main/AndroidManifest.xml', 'AndroidManifest.xml'):
        if not exists(path):
            continue
        with open(path) as f:
            xml = f.read()
        if 'foregroundServiceType' in xml:
            continue

        def add(m):
            tag = m.group(0)
            if 'ServiceTagsvc' not in tag:
                return tag
            return tag.replace('<service ', '<service android:foregroundServiceType="microphone|mediaPlayback" ', 1)
        new = re.sub(r'<service\b[^>]*?>', add, xml, flags=re.S)
        if new != xml:
            with open(path, 'w') as f:
                f.write(new)
            info('TAG: added foregroundServiceType=microphone|mediaPlayback to ServiceTagsvc in ' + path)
        else:
            info('TAG: WARNING could not find ServiceTagsvc in ' + path)



def _add_tag_file_provider(unknown_args):
    """Runs inside the dist folder: declares a FileProvider so the updater can hand the APK to the installer as content://"""
    from os.path import exists, join
    import os
    tmpl = join("templates", "AndroidManifest.tmpl.xml")
    if exists(tmpl):
        x = open(tmpl).read()
        if "tagfileprovider" not in x:
            provider = ('\n        <provider android:name="androidx.core.content.FileProvider"\n'
                        '                  android:authorities="{{ args.package }}.tagfileprovider"\n'
                        '                  android:exported="false"\n'
                        '                  android:grantUriPermissions="true">\n'
                        '            <meta-data android:name="android.support.FILE_PROVIDER_PATHS"\n'
                        '                       android:resource="@xml/tag_file_paths"/>\n'
                        '        </provider>\n')
            marker = '<activity android:name="{{args.android_entrypoint}}"'
            if marker in x:
                open(tmpl, "w").write(x.replace(marker, provider + "        " + marker, 1))
                info("Tag: FileProvider added to manifest template")
            else:
                info("Tag: WARNING manifest marker not found, FileProvider not added")
    # hand the paths file to p4a the official way (--resource src:dest): build.py copies it into res/ on every build
    import os
    res_src = os.path.join(os.path.abspath(dirname(__file__)), "tag_res")
    os.makedirs(os.path.join(res_src, "xml"), exist_ok=True)
    with open(os.path.join(res_src, "xml", "tag_file_paths.xml"), "w") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n<paths>\n'
                '    <external-files-path name="ext_files" path="." />\n'
                '    <cache-path name="cache" path="." />\n'
                '    <files-path name="files" path="." />\n</paths>\n')
    arg = res_src + ":"
    if arg not in unknown_args:
        unknown_args.append("--resource")
        unknown_args.append(arg)
        info("Tag: --resource " + arg)


def _use_shared_debug_key():
    """Make the debug build sign with ~/.android/debug.keystore (the DEBUG_KEYSTORE_B64 secret) explicitly. Without this
    gradle made a new random key for every build, so no update could install over the previous one."""
    import re
    from os.path import exists, join
    tmpl = join("templates", "build.tmpl.gradle")
    if not exists(tmpl):
        info("Tag: WARNING build.tmpl.gradle not found, signing key not pinned")
        return
    x = open(tmpl).read()
    if "tagKs" in x:
        return
    block = (
        "    def tagKs = file(System.getenv(\"TAG_DEBUG_KEYSTORE\") ?: (System.getProperty(\"user.home\") + \"/.android/debug.keystore\"))\n"
        "    if (tagKs.exists()) {\n"
        "        signingConfigs {\n"
        "            debug {\n"
        "                storeFile tagKs\n"
        "                storePassword \"android\"\n"
        "                keyAlias \"androiddebugkey\"\n"
        "                keyPassword \"android\"\n"
        "            }\n"
        "        }\n"
        "    }\n\n")
    m = re.search(r"^[ \t]*buildTypes \{", x, re.M)
    if not m:
        info("Tag: WARNING buildTypes not found, signing key not pinned")
        return
    x = x[:m.start()] + block + x[m.start():]
    x = re.sub(r"(buildTypes \{\s*debug \{)(\s*\})", r"\1\n            if (tagKs.exists()) { signingConfig signingConfigs.debug }\n        }", x, count=1)
    open(tmpl, "w").write(x)
    info("Tag: debug build pinned to ~/.android/debug.keystore")
