cask "floe" do
  arch arm: "arm64", intel: "x64"

  version "2.4.0"
  sha256 arm:   "dbc9f8da1facf45015fcf41c23aa015cff7a28836628d94eff3765a4e0183445",
         intel: "90d660a3b4916fabd7010b95c7467d1ffbdd276e8fd84352138662618da0252c"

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
