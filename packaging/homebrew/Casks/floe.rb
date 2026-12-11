cask "floe" do
  arch arm: "arm64", intel: "x64"

  version "2.4.0"
  sha256 arm:   "d49a19d030a243b4668b259e17534e0ebc6ef6420481a07ffccd6f2378edb8a8",
         intel: "5f39f245b804fef181e18e333a4d65992ae15eeecae34e6002662e0f030f89f7"

  url "https://github.com/Leo-luxy/Floe/releases/download/v#{version}/Floe-v#{version}-macos-#{arch}.dmg"
  name "Floe"
  desc "Modern cross-platform quantitative stock screening, backtesting, and AI research workbench"
  homepage "https://github.com/Leo-luxy/Floe"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on macos: :big_sur

  app "Floe.app"
  binary "#{appdir}/Floe.app/Contents/MacOS/floe"

  postflight do
    # 开源免付费公证分发：自动移除浏览器/下载产生的隔离扩展属性，使普通用户双击即可直接启动
    system_command "/usr/bin/xattr", args: ["-cr", "#{appdir}/Floe.app"], must_succeed: false
  end

  zap trash: [
    "~/Library/Application Support/Floe",
    "~/Library/Preferences/io.github.leoluxy.floe.plist",
    "~/Library/Saved Application State/io.github.leoluxy.floe.savedState",
  ]
end
