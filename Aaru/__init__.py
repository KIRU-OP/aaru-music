from Aaru.core.bot import Anony
from Aaru.core.dir import dirr
from Aaru.core.git import git
from Aaru.core.userbot import Userbot
from Aaru.misc import heroku, dbb

from .logging import LOGGER

dirr()
git()
dbb()
heroku()

app = Anony()
userbot = Userbot()

from .platforms import *

Apple = AppleAPI()
Carbon = CarbonAPI()
SoundCloud = SoundAPI()
Spotify = SpotifyAPI()
Resso = RessoAPI()
Telegram = TeleAPI()
YouTube = YouTubeAPI()
