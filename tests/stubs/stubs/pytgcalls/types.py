class AudioQuality:
    LOW, MEDIUM, HIGH, STUDIO = "low", "medium", "high", "studio"


class VideoQuality:
    SD_480p, HD_720p = "480p", "720p"


class MediaStream:
    class Flags:
        IGNORE = "ignore"

    def __init__(self, media_path, audio_parameters=None, video_parameters=None, audio_flags=None,
                 video_flags=None, ffmpeg_parameters=None, headers=None):
        self.media_path, self.kwargs = media_path, dict(
            audio_parameters=audio_parameters, video_parameters=video_parameters,
            video_flags=video_flags, headers=headers)
